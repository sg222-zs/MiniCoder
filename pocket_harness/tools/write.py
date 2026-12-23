"""File creation / overwrite."""

import os
from collections import Counter
from pathlib import Path
from typing import ClassVar

from ..attachments import failed
from ..checkpoints import record as _record_checkpoint
from ..checkpoints import wrote as _record_write
from .base import Tool
from .edit import _changed_files, saw, stale


class WriteFileTool(Tool):
    name = "write_file"
    description = (
        "Create a new file or completely overwrite an existing one. "
        "For small edits to existing files, prefer edit_file instead."
    )
    parameters: ClassVar[dict] = {
        "type": "object",
        "properties": {
            "file_path": {
                "type": "string",
                "description": "Path for the file",
            },
            "content": {
                "type": "string",
                "description": "Full file content to write",
            },
        },
        "required": ["file_path", "content"],
    }

    def execute(self, file_path: str, content: str) -> str:
        from .base import FILE_MUTATION_LOCK

        try:
            with FILE_MUTATION_LOCK:
                p = Path(file_path).expanduser().resolve()
                if stale(p):
                    return failed(f"Error: {file_path} has changed since you last read it, so it was not overwritten. "
                                  "Read it again and keep what changed, or use edit_file.")
                p.parent.mkdir(parents=True, exist_ok=True)
                _record_checkpoint(p)
                before = _text(p)
                p.write_text(content.replace("\r\n", "\n") if os.linesep == "\r\n" else content, encoding="utf-8")  # or it would be \r\r\n
                _record_write(p, p.read_bytes())
                _changed_files.add(str(p))
                saw(p)
            n_lines = content.count("\n") + (1 if content and not content.endswith("\n") else 0)
            return f"Wrote {n_lines} lines to {file_path}{_counts(before, content)}"
        except Exception as e:  # noqa: BLE001
            # boundary: the agent gets an error string, not a traceback
            return f"Error: {e}"


def _text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def _counts(before: str | None, after: str) -> str:
    """How much of a file that was there is different now."""
    if before is None:
        return ""
    old, new = Counter(before.splitlines()), Counter(after.splitlines())
    return f" (+{(new - old).total()} -{(old - new).total()})"
