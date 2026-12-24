"""File reading with line numbers."""

from pathlib import Path
from typing import ClassVar

from ..attachments import ToolResult, open_image
from ..context import _approx_tokens, shorten
from .base import Tool
from .edit import saw

MAX_TOKENS = 24_000  # of one call, a little less than any result may have (outputs.py)


class ReadFileTool(Tool):
    name = "read_file"
    description = (
        "Read a file's contents with line numbers. "
        "Always read a file before editing it."
    )
    parameters: ClassVar[dict] = {
        "type": "object",
        "properties": {
            "file_path": {
                "type": "string",
                "description": "Path to the file",
            },
            "offset": {
                "type": "integer",
                "description": "Start line (1-based). Default 1.",
            },
            "limit": {
                "type": "integer",
                "description": "Max lines to read. Default 2000. Fewer are shown if they are very long.",
            },
        },
        "required": ["file_path"],
    }

    def __init__(self, images: Path | None = None):
        """images: where to keep the pictures it opens. Without, it reads text only."""
        self._images = images
        if images is not None:
            self.description += " Also opens pictures (PNG, JPEG, WebP, GIF): you then see them."

    def execute(self, file_path: str, offset: int = 1, limit: int = 2000) -> str:
        try:
            p = Path(file_path).expanduser().resolve()
            if not p.exists():
                return f"Error: {file_path} not found"
            if not p.is_file():
                return f"Error: {file_path} is a directory, not a file"

            if self._images is not None and (image := open_image(p, self._images)) is not None:
                return ToolResult(f"[Image: {image['name']}]", [image])
            data = p.read_bytes()
            wide = data[:2] in (b"\xff\xfe", b"\xfe\xff")  # UTF-16, what > writes in PowerShell 5.1
            if not wide and b"\0" in data[:8192]:
                return f"Error: {file_path} is no text but a binary file of {len(data):,} bytes. Use a program that knows its format"
            text = data.decode("utf-16" if wide else "utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n")
            saw(p)
            lines = text.splitlines()
            total = len(lines)

            start = max(0, offset - 1)
            chunk = lines[start : start + limit]
            numbered = [f"{start + i + 1}\t{ln}" for i, ln in enumerate(chunk)]
            result = "\n".join(numbered)
            while (tokens := _approx_tokens(result)) > MAX_TOKENS and len(numbered) > 1:
                numbered = numbered[:max(1, int(len(numbered) * MAX_TOKENS / tokens * 0.95))]
                result = "\n".join(numbered)
            if tokens > MAX_TOKENS:  # a single line: a minified file, or data
                result = shorten(result, len(result) * MAX_TOKENS // tokens, "This line is too long, search it with grep or a command")

            end = start + len(numbered)
            if total > end:
                result += f"\n... ({total} lines total, showing {start+1}-{end}. Go on with offset={end+1})"
            if wide:
                result += "\n(This file is in UTF-16. edit_file and write_file write UTF-8: to change it, convert it first, or use a command)"
            return result or "(empty file)"
        except Exception as e:  # noqa: BLE001
            # boundary: the agent gets an error string, not a traceback
            return f"Error: {e}"
