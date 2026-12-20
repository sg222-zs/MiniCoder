"""Content search with regex support."""

import re
from pathlib import Path
from typing import ClassVar

from .. import docsearch
from ..attachments import failed
from .base import Tool, keep_visible, quote_untrusted

# skip these dirs to avoid noise
_SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", ".tox", "dist", "build"}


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
        matches = []
        for fp in files:
            try:
                text = fp.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            for lineno, line in enumerate(text.splitlines(), 1):
                if regex.search(line):
                    matches.append(f"{fp}:{lineno}: {line.rstrip()}")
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
        """Walk dir tree, skipping junk dirs."""
        results = []
        truncated = False
        for item in root.rglob(include or "*"):
            # skip junk dirs *inside* the search root - matching item.parts would
            # also catch an ancestor named e.g. "build" and hide the whole tree
            if any(part in _SKIP_DIRS for part in item.relative_to(root).parts):
                continue
            if item.is_file():
                results.append(item)
            if len(results) >= 5000:
                truncated = True
                break
        return results, truncated
