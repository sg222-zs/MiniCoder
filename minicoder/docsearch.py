"""Regex search in PDF, Word and Excel files, for the grep tool.

There is no index to build and none that can be out of date: the model searches
the documents themselves, tries other words if it has to, and then reads the
places it found with read_document. Only the extracted text is cached, since
parsing a long PDF takes seconds.

Documents differ from source code in two ways that matter for a search:
- a line of a PDF ends where the page is full, often inside a word or a
  Chinese phrase. So a page is searched as one line, and a hit is shown with
  the text around it
- spaces are not reliable. Some people put one between Chinese and Latin text,
  others do not, and some PDFs lose those between words. So what is not found
  as it stands is searched again without them
"""

import contextlib
import gzip
import hashlib
import json
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

from .documents import NO_TEXT, SUFFIXES, UNREADABLE, DocumentError, open_document

CACHE = Path.home() / ".minicoder" / "cache" / "documents"
CACHE_VERSION = 1  # raise it when documents.py extracts something else
KEEP = 30 * 86400  # seconds an unused entry stays
BUDGET = 60  # seconds of parsing per search; the rest is left for the next one
PER_FILE = 8  # hits shown of one file, so that the first file does not hide the others
IN_ALL = 60
AROUND = 90  # characters shown before and after a hit
UNSUPPORTED = (".doc", ".xls", ".ppt", ".pptx")

_CJK = "⺀-鿿豈-﫿＀-￯\U00020000-\U0003ffff"
_WRAPPED = re.compile(rf"(?<=[{_CJK}]) *\n *(?=[{_CJK}])")
_HYPHENATED = re.compile(r"(?<=[^\W\d_])-\n(?=[a-z])")
_SPACE = r"(?:\\s|\\ | )[*+?]?"  # how a pattern spells a space
# what to leave out, in the text and in the pattern: spaces next to Chinese, then all of them
_CJK_SPACES = re.compile(rf"(?<=[{_CJK}])\s+|\s+(?=[{_CJK}])"), re.compile(rf"(?<=[{_CJK}]){_SPACE}|{_SPACE}(?=[{_CJK}])")
_ALL_SPACES = re.compile(r"\s+"), re.compile(_SPACE)


@dataclass
class Found:
    lines: list[str] = field(default_factory=list)  # the path of a document, then its hits, indented
    hits: int = 0
    notes: list[str] = field(default_factory=list)  # why the search may have missed something


def is_document(path: Path) -> bool:
    return path.suffix.lower() in SUFFIXES


def search(pattern: str, files: list[Path]) -> Found:
    """Where the pattern occurs, ignoring case. `files` may contain others,
    of which only the kinds nobody here can read are mentioned."""
    regexes = [re.compile(pattern, re.IGNORECASE)]
    for _, in_pattern in (_CJK_SPACES, _ALL_SPACES):
        try:
            regexes.append(re.compile(in_pattern.sub("", pattern), re.IGNORECASE))
        except re.error:
            regexes.append(regexes[0])
    found, waiting, spent = Found(), 0, 0.0
    for path in files:
        if not is_document(path):
            continue
        try:
            sections = _cached(path)
            if sections is None:
                if spent > BUDGET:
                    waiting += 1
                    continue
                began = time.monotonic()
                sections = _parse(path)
                spent += time.monotonic() - began
        except (DocumentError, OSError) as e:
            found.notes.append(f"{path} could not be searched: {e}")
            continue
        blank = sum(text.startswith((NO_TEXT, UNREADABLE)) for _, text in sections)
        if blank:
            found.notes.append(f"{path}: {blank} of {len(sections)} pages have no text, they may be scanned images")
        _search_one(path, sections, regexes, found)
    other = sorted({p.suffix.lower() for p in files if p.suffix.lower() in UNSUPPORTED})
    if other:
        found.notes.append(f"{', '.join(other)} files were not searched, the format is not supported")
    if waiting:
        found.notes.append(f"{waiting} documents were not searched yet, because reading them takes long. Search again to go on")
    return found


def whole_text(path: Path) -> tuple[str, str]:
    """All of a document as read_document shows it, and how long it is in its own terms."""
    sections = _cached(path) or _parse(path)
    text = "\n\n".join((f"[{label}]\n" if label else "") + text for label, text in sections)
    return text, f"{len(sections)} pages" if path.suffix.lower() == ".pdf" else ""


# -- one document --------------------------------------------------------------------------


def _search_one(path: Path, sections: list[tuple[str, str]], regexes: list[re.Pattern], found: Found) -> None:
    exact, next_to_cjk, no_spaces = regexes
    units = list(_units(sections, path.suffix.lower()))
    matches = [(unit, _spans(exact, unit[1]) or _spans_without(_CJK_SPACES[0], next_to_cjk, unit[1])) for unit in units]
    if not any(spans for _, spans in matches):
        # whole words only: "our ate" does not contain "rate"
        matches = [(unit, [
            (a, b) for a, b in _spans_without(_ALL_SPACES[0], no_spaces, unit[1])
            if not re.match(r"[a-z]{2}", unit[1][max(0, a - 1):a + 1], re.IGNORECASE)
            and not re.match(r"[a-z]{2}", unit[1][b - 1:b + 1], re.IGNORECASE)
        ]) for unit in units]
    hits, more = [], []
    for (place, text, header), spans in matches:
        if not spans:
            continue
        if len(hits) >= PER_FILE or found.hits + len(hits) >= IN_ALL:
            more.append(place)
            continue
        if header and header not in hits:
            hits.append(header)
        hits += [f"  [{place}] {snippet}" for snippet in _snippets(text, spans)]
    if more:
        shown = "; ".join(more[:10]) + ("; ..." if len(more) > 10 else "")
        hits.append(f"  {len(more)} more places, not shown: {shown}")
    if hits:
        found.lines += [str(path), *hits]
        found.hits += len(hits)


def _units(sections: list[tuple[str, str]], suffix: str):
    """(place, text, header) for each piece that is searched as one line: a
    page, a paragraph or a row. The place is what read_document needs to show
    it, and what an answer can name as its source."""
    if suffix == ".pdf":
        for label, text in sections:
            if not text.startswith((NO_TEXT, UNREADABLE)):
                yield label, _flow(text), None
        return
    position, heading = 0, ""  # position: the offset in the sense of read_document
    for label, text in sections:
        start = position + (len(label) + 3 if label else 0)  # "[label]\n"
        position = start + len(text) + 2
        sheet = re.sub(r", rows \d+-\d+$", "", label)
        if suffix != ".docx" and sheet != heading:
            heading, first = sheet, text.partition("\n")[0]
        for line in text.split("\n"):
            # a little earlier, so that the beginning of the sentence or table is there too
            offset = max(0, start - 300)
            start += len(line) + 1
            if not line.strip():
                continue
            if suffix == ".docx":
                if re.match(r"#{1,6} ", line):
                    heading = line.lstrip("# ")
                yield f"offset {offset}" + (f', under "{heading[:60]}"' if heading else ""), line, None
            else:
                row, _, cells = line.partition(": ")
                # the first row usually has the names of the columns
                header = f"  [{sheet}, row {first.partition(': ')[0]}] {first.partition(': ')[2][:300]}"
                yield f"{sheet}, row {row}, offset {offset}", cells, header if line != first else None


def _flow(text: str) -> str:
    """Undo the line breaks of a printed page."""
    return " ".join(_HYPHENATED.sub("", _WRAPPED.sub("", text)).split())


def _spans(regex: re.Pattern, text: str) -> list[tuple[int, int]]:
    return [match.span() for match in regex.finditer(text) if match.end() > match.start()]


def _spans_without(spaces: re.Pattern, regex: re.Pattern, text: str) -> list[tuple[int, int]]:
    """Where the regex matches once the spaces are left out, as positions in the text itself."""
    kept, at = [], 0
    for space in spaces.finditer(text):
        kept += range(at, space.start())
        at = space.end()
    if not at:
        return _spans(regex, text)
    kept += range(at, len(text))
    return [(kept[a], kept[b - 1] + 1) for a, b in _spans(regex, "".join(text[i] for i in kept))]


def _snippets(text: str, spans: list[tuple[int, int]]) -> list[str]:
    """The first hits in their surroundings; close ones share a snippet."""
    windows: list[list[int]] = []
    for a, b in spans:
        start, end = max(0, a - AROUND), min(len(text), min(b, a + 200) + AROUND)
        if windows and start <= windows[-1][1]:
            windows[-1][1] = end
        else:
            windows.append([start, end])
    shown = [("…" if a else "") + text[a:b][:600].strip() + ("…" if b < len(text) or b - a > 600 else "") for a, b in windows[:3]]
    if len(windows) > 3:
        shown[-1] += f" (and {len(windows) - 3} more here)"
    return shown


# -- extracted text --------------------------------------------------------------------------


def _stamp(path: Path) -> list[int]:
    # the time of the last change of any kind as well: `cp -p` and some
    # editors bring an old modification time along
    info = path.stat()
    return [CACHE_VERSION, info.st_mtime_ns, info.st_ctime_ns, info.st_size]


def _entry(path: Path) -> Path:
    return CACHE / (hashlib.sha256(str(path).encode("utf-8", "surrogateescape")).hexdigest()[:32] + ".json.gz")


def _cached(path: Path) -> list[tuple[str, str]] | None:
    entry = _entry(path)
    try:
        with gzip.open(entry, "rt", encoding="utf-8") as f:
            kept = json.load(f)
        if kept["stamp"] != _stamp(path):
            return None
        sections = [(str(label), str(text)) for label, text in kept["sections"]]
    except FileNotFoundError:
        path.stat()  # raises if it is the document that is gone
        return None
    except (OSError, EOFError, ValueError, KeyError, TypeError):
        return None
    with contextlib.suppress(OSError):
        os.utime(entry)  # still in use, see _tidy()
    return sections


def _parse(path: Path) -> list[tuple[str, str]]:
    stamp = _stamp(path)  # before reading: if the file changes meanwhile, the entry is stale at once
    sections = list(open_document(path)[1])
    entry = _entry(path)
    # one entry per document, replaced when it changes. Compressed, which also
    # keeps a search of the home directory from finding everything twice
    temporary = entry.with_suffix(f".{os.getpid()}.{time.monotonic_ns()}.tmp")
    try:
        CACHE.mkdir(parents=True, exist_ok=True, mode=0o700)
        _tidy()
        with gzip.open(temporary, "wt", encoding="utf-8", errors="replace", compresslevel=5) as f:
            json.dump({"stamp": stamp, "sections": sections}, f, ensure_ascii=False)
        os.replace(temporary, entry)
    except OSError:
        with contextlib.suppress(OSError):
            temporary.unlink()  # searching works without the cache, only slower
    return sections


def _tidy() -> None:
    """Forget documents that nobody has searched for a while."""
    for entry in os.scandir(CACHE):
        with contextlib.suppress(OSError):
            if time.time() - entry.stat().st_mtime > KEEP:
                os.unlink(entry.path)
