"""Safe single-file deletion with checkpoint undo support."""

from pathlib import Path
from typing import ClassVar

from ..attachments import failed
from ..checkpoints import record as _record_checkpoint
from .base import Tool
from .edit import _changed_files, _seen, stale


class DeleteFileTool(Tool):
    name = "delete_file"
    description = (
        "Delete a single file (never a directory). "
        "Prefer this over shell delete commands for removing temporary or project files inside the workspace; "
        "deletions are recorded for undo."
    )
    parameters: ClassVar[dict] = {
        "type": "object",
        "properties": {
            "file_path": {
                "type": "string",
                "description": "Path to the file to delete",
            },
        },
        "required": ["file_path"],
    }

    def execute(self, file_path: str) -> str:
        from .base import FILE_MUTATION_LOCK

        try:
            with FILE_MUTATION_LOCK:
                raw = Path(file_path).expanduser()
                # Check symlink without following so deleting a symlink removes the link itself.
                if not raw.is_symlink() and not raw.exists():
                    return failed(f"Error: {file_path} not found")
                if raw.is_dir() and not raw.is_symlink():
                    return failed(f"Error: {file_path} is a directory; delete_file only removes single files")
                p = raw.parent.resolve() / raw.name if raw.is_symlink() else raw.resolve()
                if stale(p):
                    return failed(
                        f"Error: {file_path} has changed since you last read it, so it was not deleted. "
                        "Read it again before deleting."
                    )
                if not p.is_symlink():
                    _record_checkpoint(p)
                p.unlink()
                _changed_files.add(str(p))
                _seen.pop(str(p), None)
            return f"Deleted {file_path}"
        except Exception as e:  # noqa: BLE001
            return failed(f"Error: {e}")
