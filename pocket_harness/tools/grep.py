"""Content search with regex support."""

import os
import re
from pathlib import Path
from typing import ClassVar

from .. import docsearch
from ..attachments import failed
from .base import SKIP_DIRS, Tool, below, git_ignored, is_below, keep_visible, quote_untrusted, short_path

_OTHER_BREAKS = re.compile("[\v\f\x1c-\x1e\x85\u2028\u2029]")  # str.splitlines() ends a line there, ^ and $ do not
MAX_LINE = 400  # characters. One hit in a minified file would otherwise fill the context


class GrepTool(Tool):
    name = "grep"
    description = (
        "Search file contents with regex. "
        "Returns matching lines with file path and line number."
    )
    parameters: ClassVar[dict] = {
        "type": "object",
        "properties": {
            "pattern": {
                "type": "string",
                "description": "Regex pattern to search for",
            },
            "path": {
                "type": "string",
                "description": "File or directory to search (default: cwd)",
            },
            "include": {
                "type": "string",
                "description": "Only search files matching this glob (e.g. '*.py')",
            },
        },
        "required": ["pattern"],
    }

    def __init__(self, visible=None, documents: bool = False):
        # Permission.visible: approving a search does not open every file in it
        self._visible = visible
        self._documents = documents
        if documents:
            self.description += (
                " Also searches the text of PDF, Word (.docx) and Excel (.xlsx) files, there ignoring case. Each hit "
                "names its page, offset or row, so that you can open the place with read_document."
            )

    def execute(self, pattern: str, path: str = ".", include: str | None = None) -> str:
        try:
            regex = re.compile(pattern)
        except re.error as e:
            return failed(f"Invalid regex: {e}")

        base = Path(path).expanduser().resolve()
        if not base.exists():
            return failed(f"Error: {path} not found")

        note = ""
        if base.is_file():
            files = [base]
            scan_truncated = False
        else:
            files, scan_truncated = self._walk(base, include)
            if self._visible is not None:
                files, note = keep_visible(files, self._visible(base))

        documents = ""
        if self._documents:
            documents, files = self._search_documents(pattern, files, path), [f for f in files if not docsearch.is_document(f)]
            note = documents + note

        scan_limit_msg = "... (5000 file scan limit reached; results may be incomplete)"
        matches, at_once = [], _at_once(pattern)
        for fp in files:
            try:
                text = _text(fp)
            except OSError:
                continue
            if at_once is not None and not at_once.search(text) and not _OTHER_BREAKS.search(text):
                continue
            for lineno, line in enumerate(text.splitlines(), 1):
                if hit := regex.search(line):
                    matches.append(f"{short_path(fp)}:{lineno}: {_around(line.rstrip(), hit.start())}")
                    if len(matches) >= 200:
                        matches.append("... (200 match limit reached)")
                        if scan_truncated:
                            matches.append(scan_limit_msg)
                        return "\n".join(matches) + note

        if matches:
            if scan_truncated:
                matches.append(scan_limit_msg)
            return "\n".join(matches) + note
        if scan_truncated:
            return f"No matches found in scanned files.\n{scan_limit_msg}{note}"
        if base.is_dir() and git_ignored(base, include or ""):
            note += "\n(files that git ignores were not searched: name the directory or file to search it)"
        return f"No matches found{' in text files' if documents else ''}.{note}"

    @staticmethod
    def _search_documents(pattern: str, files: list[Path], source: str) -> str:
        """What to add to the result; empty if there are no documents."""
        found = docsearch.search(pattern, files)
        out = ""
        if found.lines:
            out = "\nIn documents:\n" + quote_untrusted("\n".join(found.lines), "document text", source)
        elif any(map(docsearch.is_document, files)):
            out = "\nNo matches found in documents."
        notes = found.notes[:10] + ([f"and {len(found.notes) - 10} more notes like these"] if len(found.notes) > 10 else [])
        return out + "".join(f"\n({note})" for note in notes)

    @staticmethod
    def _walk(root: Path, include: str | None) -> tuple[list[Path], bool]:
        """Walk dir tree, skipping junk dirs and what git ignores."""
        results, ignored = [], git_ignored(root, include or "")
        if include and ("/" in include or os.sep in include):  # a path, which only rglob() understands
            found = (p for p in root.rglob(include) if SKIP_DIRS.isdisjoint(p.relative_to(root).parts) and not is_below(p, ignored))
        else:
            found = below(root, include or "*", ignored)
        for item in found:
            if item.is_file():
                results.append(item)
            if len(results) >= 5000:
                return results, True
        return results, False


def _text(path: Path) -> str:
    """Empty for a binary file, as for git: a hit in one says nothing, and reading it as text takes long."""
    data = path.read_bytes()
    return "" if b"\0" in data[:8000] else data.decode("utf-8", "ignore").replace("\r\n", "\n").replace("\r", "\n")


def _at_once(pattern: str) -> re.Pattern | None:
    """To look through a whole file first, instead of through each of its lines: most files have no hit.
    Only for patterns that find in the text what they find in a line, and take no longer: none that
    look around, or have a set or a class that runs on over the end of a line."""
    simple = re.fullmatch(r"(?:[^\\[(?*+{]|\\[^A-Za-z0-9]|\\[bwd]|\((?:\?(?::|i(?=[:)])))?|(?<=[^(*+?}])[*+?]\??)*", pattern)
    try:
        return re.compile(pattern, re.MULTILINE) if simple else None
    except re.error:
        return None


def _around(line: str, at: int) -> str:
    """The line, or of a very long one the part with the hit."""
    if len(line) <= MAX_LINE:
        return line
    start = max(0, min(at - MAX_LINE // 4, len(line) - MAX_LINE))
    return f"{'... ' if start else ''}{line[start:start + MAX_LINE]} ... (line of {len(line)} characters)"
