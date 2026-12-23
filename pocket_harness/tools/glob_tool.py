"""File pattern matching."""

import os
import re
from pathlib import Path
from typing import ClassVar

from .base import SKIP_DIRS, Tool, below, git_ignored, is_below, keep_visible, short_path


class GlobTool(Tool):
    name = "glob"
    description = (
        "Find files matching a glob pattern. "
        "Supports ** for recursive matching (e.g. '**/*.py')."
    )
    parameters: ClassVar[dict] = {
        "type": "object",
        "properties": {
            "pattern": {
                "type": "string",
                "description": "Glob pattern, e.g. '**/*.py' or 'src/**/*.ts'",
            },
            "path": {
                "type": "string",
                "description": "Directory to search in (default: cwd)",
            },
        },
        "required": ["pattern"],
    }

    def __init__(self, visible=None):
        self._visible = visible  # see GrepTool

    def execute(self, pattern: str, path: str = ".") -> str:
        try:
            base = Path(path).expanduser().resolve()
            if not base.exists():
                return f"Error: {path} not found"
            if not base.is_dir():
                return f"Error: {path} is not a directory"

            note, skipped = "", 0
            junk = any(name in pattern for name in SKIP_DIRS)  # that is what the model wants to see
            ignored = frozenset() if junk else git_ignored(base, pattern)
            # src/**/*.py, the usual kind: the places that are left out below are not even entered
            usual = None if junk else re.fullmatch(r"((?:[^*?\[/\\]+/)*)\*\*/([^/\\]+)", pattern)
            if usual and usual[2] != "**" and ".." not in usual[1].split("/"):
                hits = list(below(base / usual[1], usual[2], ignored, left_out := []))
                names = sorted({*left_out} - {".git", "__pycache__"}) or (["files that git ignores"] if ignored and not hits else [])
                if names:
                    note = f"\n(not looked into: {', '.join(names[:5])}{', ...' if len(names) > 5 else ''}. Name the directory to see what is in it)"
            else:
                hits = list(base.glob(pattern))
                if not junk:  # or the first 100 may be all from node_modules
                    found = len(hits)
                    inside = len(str(base))
                    hits = [h for h in hits if SKIP_DIRS.isdisjoint(str(h)[inside:].split(os.sep)) and not is_below(h, ignored)]
                    skipped = found - len(hits)
            if self._visible is not None:
                hits, hidden = keep_visible(hits, self._visible(base))
                note += hidden
            if skipped:
                note += f"\n({skipped} more in node_modules, build and the like, or ignored by git: name the directory to see them)"
            # sort by mtime, newest first
            hits.sort(key=lambda p: p.stat().st_mtime if p.exists() else 0, reverse=True)

            total = len(hits)
            shown = hits[:100]
            lines = [short_path(h) for h in shown]
            result = "\n".join(lines)

            if total > 100:
                result += f"\n... ({total} matches, showing first 100)"
            return (result or "No files matched.") + note
        except Exception as e:  # noqa: BLE001
            # boundary: the agent gets an error string, not a traceback
            return f"Error: {e}"
