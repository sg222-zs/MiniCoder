"""Retrieval-based code search: a BM25 index over functions, classes and windows.

grep finds a string you already know. In an unfamiliar repository the model
first has to guess that string, and it often takes several rounds. This
module answers "where is X done?" with a ranked list of code locations
instead (see docs/改造方案.md, section 5).

Pipeline:
1. files    -- `git ls-files` when inside a git repo (honours .gitignore),
               otherwise a walk that skips grep's junk dirs; binary and huge
               files are left out
2. chunks   -- Python is cut with `ast` into one chunk per function, class
               and method; everything else into overlapping 60-line windows
3. tokens   -- identifiers split on snake_case and camelCase, lower-cased,
               with the whole identifier kept as an extra token so an exact
               name still beats its parts; the file path counts too
4. BM25     -- hand-written below, no dependencies
5. freshness-- every query re-stats the files and re-chunks only the ones
               whose mtime/size changed, so code the agent just edited is
               searchable at once

No embeddings: in code search the exact identifier matters most, BM25 costs
nothing to run, and its scores can be explained term by term.
"""

from __future__ import annotations

import ast
import math
import os
import re
import subprocess
import threading
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from .context import estimate_tokens
from .tools.base import SKIP_DIRS

MAX_FILES = 20_000
MAX_FILE_BYTES = 512 * 1024
WINDOW = 60  # lines per chunk for non-Python files
STRIDE = 50  # windows overlap by WINDOW - STRIDE lines
MAX_MODULE_CHUNK = 60  # module-level code outside defs, split the same way

# BM25 parameters (the usual defaults)
K1 = 1.5  # term-frequency saturation: how fast repeated hits stop helping
B = 0.75  # length normalisation: 0 = ignore chunk length, 1 = fully normalise

# words that appear in nearly every chunk and only add noise
_STOPWORDS = frozenset(
    ["self", "cls", "def", "class", "return", "import", "from", "the", "and", "for", "if", "else", "elif", "in", "is", "not", "none", "true", "false", "to", "of", "or", "with", "as", "this", "that", "it", "be", "are", "was", "on", "by", "at"]
)

_WORD_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*|[0-9]+")
_CAMEL_RE = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|[0-9]+")


def tokenize(text: str) -> list[str]:
    """Split text into search terms.

    ``parseConfigFile`` -> parse, config, file, parseconfigfile
    ``parse_config``    -> parse, config, parse_config
    """
    out: list[str] = []
    for word in _WORD_RE.findall(text):
        parts = [p for piece in word.split("_") for p in _CAMEL_RE.findall(piece)]
        lowered = [p.lower() for p in parts]
        out.extend(t for t in lowered if len(t) >= 2 and t not in _STOPWORDS)
        whole = word.strip("_").lower()
        if len(parts) > 1 and len(whole) >= 2:
            out.append(whole)
    return out


@dataclass
class Chunk:
    path: str  # relative to the index root, with forward slashes
    start: int  # 1-based, inclusive
    end: int
    kind: str  # function | method | class | module | window
    name: str = ""  # qualified, e.g. "Config.from_env"
    signature: str = ""
    doc: str = ""  # first line of the docstring
    header_end: int = 0  # classes: last line before the first method (0 = end)
    tf: Counter = field(default_factory=Counter)
    length: int = 0


# -- chunking ---------------------------------------------------------------


def _first_doc_line(node) -> str:
    doc = ast.get_docstring(node)
    return doc.strip().splitlines()[0] if doc and doc.strip() else ""


def _signature(node) -> str:
    if isinstance(node, ast.ClassDef):
        bases = ", ".join(ast.unparse(b) for b in node.bases)
        return f"class {node.name}({bases})" if bases else f"class {node.name}"
    prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
    sig = f"{prefix} {node.name}({ast.unparse(node.args)})"
    if node.returns is not None:
        sig += f" -> {ast.unparse(node.returns)}"
    return sig


def _start(node) -> int:
    return min([node.lineno] + [d.lineno for d in node.decorator_list])


def _windows(path: str, lines: list[str], first: int, last: int, kind: str, size: int, stride: int):
    """Chunks of `size` lines over lines[first-1:last], skipping blank ones."""
    start = first
    while start <= last:
        end = min(start + size - 1, last)
        if any(lines[i].strip() for i in range(start - 1, end)):
            yield Chunk(path, start, end, kind)
        if end == last:
            break
        start += stride


def chunk_python(path: str, text: str) -> list[Chunk] | None:
    """One chunk per function, class and method; None if it does not parse."""
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return None
    lines = text.splitlines()
    chunks: list[Chunk] = []
    covered: set[int] = set()

    def add_def(node, qualname: str, kind: str):
        start, end = _start(node), node.end_lineno or node.lineno
        chunks.append(Chunk(path, start, end, kind, qualname, _signature(node), _first_doc_line(node)))
        covered.update(range(start, end + 1))

    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            add_def(node, node.name, "function")
        elif isinstance(node, ast.ClassDef):
            methods = [n for n in node.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
            for m in methods:
                add_def(m, f"{node.name}.{m.name}", "method")
            # the class chunk is its header, docstring and attributes: the
            # methods already have chunks of their own
            start, end = _start(node), node.end_lineno or node.lineno
            header_end = (_start(methods[0]) - 1) if methods else end
            chunks.append(
                Chunk(path, start, end, "class", node.name, _signature(node), _first_doc_line(node),
                      header_end=header_end)
            )
            covered.update(range(start, end + 1))

    # module-level code outside any def (imports, constants, main guard)
    run_start = None
    for lineno in range(1, len(lines) + 2):
        free = lineno <= len(lines) and lineno not in covered
        if free and run_start is None:
            run_start = lineno
        elif not free and run_start is not None:
            chunks.extend(_windows(path, lines, run_start, lineno - 1, "module", MAX_MODULE_CHUNK, MAX_MODULE_CHUNK))
            run_start = None
    return chunks


def chunk_file(path: str, text: str) -> list[Chunk]:
    chunks = chunk_python(path, text) if path.endswith(".py") else None
    if chunks is None:
        chunks = list(_windows(path, text.splitlines(), 1, len(text.splitlines()), "window", WINDOW, STRIDE))
    lines = text.splitlines()
    path_terms = tokenize(path.replace("/", " ").replace(".", " "))
    for c in chunks:
        body_end = c.header_end or c.end
        body = "\n".join(lines[c.start - 1 : body_end])
        terms = tokenize(body) + path_terms
        # light field weighting: the name and signature count twice, so the
        # definition of `parse_config` outranks a chunk that merely calls it
        terms += tokenize(f"{c.name} {c.signature}")
        c.tf = Counter(terms)
        c.length = len(terms)
    return chunks


# -- the index --------------------------------------------------------------


@dataclass
class _FileEntry:
    stamp: tuple[int, int]  # (mtime_ns, size)
    chunks: list[Chunk]
    lines: list[str]


@dataclass
class Hit:
    chunk: Chunk
    score: float
    lines: list[str]


class RepoIndex:
    """BM25 over the chunks of one directory tree, refreshed on every query."""

    def __init__(self, root: str, max_files: int = MAX_FILES, visible=None):
        self.root = os.path.realpath(root)
        self._visible = visible(self.root) if visible is not None else None  # Permission.visible
        self.max_files = max_files
        self._files: dict[str, _FileEntry] = {}
        self._df: Counter = Counter()  # term -> number of chunks containing it
        self._n_chunks = 0
        self._total_len = 0
        self._lock = threading.Lock()
        self.truncated = False  # more than max_files candidates

    # file discovery
    def list_files(self) -> list[str]:
        files = self._git_files()
        if files is None:
            files = self._walk_files()
        if self._visible is not None:
            files = [f for f in files if self._visible(Path(self.root, f))]
        self.truncated = len(files) > self.max_files
        return sorted(files)[: self.max_files]

    def _git_files(self) -> list[str] | None:
        try:
            proc = subprocess.run(
                ["git", "-c", "core.fsmonitor=false", "-C", self.root, "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
                capture_output=True, timeout=30, check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        if proc.returncode != 0:
            return None  # not a git repository
        names = proc.stdout.decode("utf-8", errors="replace").split("\0")
        # ls-files also lists deleted-but-tracked files; keep what exists
        return [n for n in dict.fromkeys(names) if n and os.path.isfile(os.path.join(self.root, n))]

    def _walk_files(self) -> list[str]:
        out = []
        for dirpath, dirnames, filenames in os.walk(self.root):
            dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
            rel_dir = os.path.relpath(dirpath, self.root)
            for name in filenames:
                rel = name if rel_dir == "." else f"{rel_dir}/{name}"
                out.append(rel.replace(os.sep, "/"))
                if len(out) > self.max_files:
                    return out
        return out

    # incremental refresh
    def refresh(self) -> None:
        with self._lock:
            self._refresh()

    def _refresh(self) -> None:
        seen = set()
        for rel in self.list_files():
            full = os.path.join(self.root, rel)
            try:
                st = os.stat(full)
            except OSError:
                continue
            seen.add(rel)
            stamp = (st.st_mtime_ns, st.st_size)
            old = self._files.get(rel)
            if old is not None and old.stamp == stamp:
                continue
            if old is not None:
                self._drop(rel)
            entry = self._load(rel, full, stamp, st.st_size)
            if entry is not None:
                self._add(rel, entry)
        for rel in [r for r in self._files if r not in seen]:
            self._drop(rel)

    def _load(self, rel: str, full: str, stamp, size: int) -> _FileEntry | None:
        if size > MAX_FILE_BYTES:
            return None
        try:
            raw = Path(full).read_bytes()
        except OSError:
            return None
        if b"\0" in raw[:8192]:
            return None  # binary
        text = raw.decode("utf-8", errors="ignore")
        return _FileEntry(stamp, chunk_file(rel, text), text.splitlines())

    def _add(self, rel: str, entry: _FileEntry) -> None:
        self._files[rel] = entry
        for c in entry.chunks:
            self._df.update(c.tf.keys())
            self._n_chunks += 1
            self._total_len += c.length

    def _drop(self, rel: str) -> None:
        entry = self._files.pop(rel)
        for c in entry.chunks:
            for term in c.tf:
                self._df[term] -= 1
                if self._df[term] <= 0:
                    del self._df[term]
            self._n_chunks -= 1
            self._total_len -= c.length

    # scoring
    def idf(self, term: str) -> float:
        """Rare terms weigh more. The +1 inside the log keeps it positive
        even for a term found in more than half of the chunks."""
        df = self._df.get(term, 0)
        return math.log(1 + (self._n_chunks - df + 0.5) / (df + 0.5))

    def bm25(self, chunk: Chunk, terms: list[str], avgdl: float) -> float:
        score = 0.0
        norm = K1 * (1 - B + B * chunk.length / avgdl)
        for t in terms:
            tf = chunk.tf.get(t, 0)
            if tf:
                score += self.idf(t) * tf * (K1 + 1) / (tf + norm)
        return score

    def search(self, query: str, top_k: int = 10) -> list[Hit]:
        terms = list(dict.fromkeys(tokenize(query)))
        if not terms:
            return []
        with self._lock:
            self._refresh()
            if not self._n_chunks:
                return []
            avgdl = max(self._total_len / self._n_chunks, 1.0)
            hits = []
            for entry in self._files.values():
                for c in entry.chunks:
                    s = self.bm25(c, terms, avgdl)
                    if s > 0:
                        hits.append(Hit(c, s, entry.lines))
        hits.sort(key=lambda h: (-h.score, h.chunk.path, h.chunk.start))
        return hits[:top_k]

    # repository map
    def repo_map(self, max_tokens: int = 2000) -> str:
        """Files with their top-level classes and functions, in path order,
        cut to roughly max_tokens. Methods are listed by name only."""
        with self._lock:
            self._refresh()
            files = sorted(self._files.items())
        lines: list[str] = []
        used = 0
        shown = 0
        with_symbols = [(rel, e) for rel, e in files if any(c.kind in ("function", "class") for c in e.chunks)]
        for rel, entry in with_symbols:
            block = [rel]
            methods: dict[str, list[str]] = {}
            for c in entry.chunks:
                if c.kind == "method":
                    cls, _, meth = c.name.partition(".")
                    methods.setdefault(cls, []).append(meth)
            for c in sorted(entry.chunks, key=lambda c: c.start):
                if c.kind == "function":
                    block.append("  " + _clip(c.signature))
                elif c.kind == "class":
                    names = methods.get(c.name, [])
                    suffix = f": {', '.join(names)}" if names else ""
                    block.append("  " + _clip(c.signature + suffix))
            cost = estimate_tokens([{"content": "\n".join(block)}])
            if used + cost > max_tokens:
                break
            lines.extend(block)
            used += cost
            shown += 1
        rest = len(with_symbols) - shown
        if rest:
            lines.append(f"... ({rest} more files with symbols not shown; use search_code)")
        return "\n".join(lines)


def _clip(text: str, width: int = 110) -> str:
    return text if len(text) <= width else text[: width - 3] + "..."


def format_hits(hits: list[Hit], query: str, max_chars: int = 4000) -> str:
    """One header line per hit plus a few lines of code, capped in total."""
    if not hits:
        return (
            f"No results for {query!r}. Code is indexed by English identifiers and words: "
            "try other names, or grep for an exact string."
        )
    terms = set(tokenize(query))
    out: list[str] = []
    used = 0
    for i, hit in enumerate(hits):
        c = hit.chunk
        head = f"{c.path}:{c.start}-{c.end}"
        if c.signature:
            head += f"  {c.signature}"
        if c.doc:
            head += f'   "{_clip(c.doc, 80)}"'
        block = [_clip(head, 200)] + [
            f"    {n:>4} | {_clip(hit.lines[n - 1].rstrip(), 120)}" for n in _preview_lines(hit, terms)
        ]
        text = "\n".join(block)
        if out and used + len(text) > max_chars:
            out.append(f"... ({len(hits) - i} more results cut to keep the output short)")
            break
        out.append(text)
        used += len(text) + 1
    return "\n".join(out)


def _preview_lines(hit: Hit, terms: set[str], head: int = 2, matches: int = 2) -> list[int]:
    """The chunk's first lines, plus a couple of lines that contain query terms."""
    c = hit.chunk
    span = range(c.start, min(c.end, len(hit.lines)) + 1)
    picked = [n for n in span if hit.lines[n - 1].strip()][:head]
    for n in span:
        if len(picked) >= head + matches:
            break
        if n not in picked and terms & set(tokenize(hit.lines[n - 1])):
            picked.append(n)
    return sorted(picked)
