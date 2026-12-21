"""read_document: text of PDF, Word and Excel files."""

from pathlib import Path
from typing import ClassVar

from ..documents import DocumentError, open_document
from .base import Tool, quote_untrusted

MAX_CHARS = 20_000


class ReadDocumentTool(Tool):
    name = "read_document"
    description = (
        "Read the text of a PDF, Word (.docx) or Excel (.xlsx) file. Each part is labelled with its "
        "page, or its sheet and rows, so you can say where something stands."
    )
    parameters: ClassVar[dict] = {
        "type": "object",
        "properties": {
            "file_path": {
                "type": "string",
                "description": "Path to the file",
            },
            "pages": {
                "type": "string",
                "description": "PDF only: pages to read, e.g. '3', '3-7' or '12-'. Default all.",
            },
            "sheet": {
                "type": "string",
                "description": "Excel only: name of one sheet. Default all.",
            },
            "offset": {
                "type": "integer",
                "description": "Character to start from, to continue a long document. Default 0.",
            },
        },
        "required": ["file_path"],
    }

    def execute(self, file_path: str, pages: str | None = None, sheet: str | None = None, offset: int = 0) -> str:
        try:
            path = Path(file_path).expanduser().resolve()
            if not path.is_file():
                return f"Error: {file_path} not found"
            summary, sections = open_document(path, pages or None, sheet or None)
            text, after = _window(sections, max(0, offset))
        except (DocumentError, OSError) as e:
            return f"Error: {e}"
        note = f"\nThere is more; continue with offset={after}" if after is not None else ""
        if note and path.suffix.lower() == ".pdf":
            note += ", or pick pages"
        return f"{summary}\n" + quote_untrusted(text or "(nothing at this offset)", "document", file_path) + note


def _window(sections, offset: int) -> tuple[str, int | None]:
    """MAX_CHARS of the labelled text from offset on, and the offset to
    continue from, or None at the end. Reads no further than it has to."""
    out, room, position = [], MAX_CHARS, 0
    for label, text in sections:
        block = (f"[{label}]\n" if label else "") + text + "\n\n"
        start, position = offset - position, position + len(block)
        if start >= len(block):
            continue
        if not room:
            return "".join(out).rstrip(), offset + MAX_CHARS
        if start > 0 and label:
            out.append(f"[{label}, continued]\n")
        part = block[max(start, 0):][:room]
        out.append(part)
        room -= len(part)
        if max(start, 0) + len(part) < len(block):
            return "".join(out).rstrip(), offset + MAX_CHARS
    return "".join(out).rstrip(), None
