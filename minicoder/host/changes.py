"""The files that a conversation changed: how they were, against how they are now."""

import contextlib
import os
from pathlib import Path

from .. import checkpoints
from ..tools.edit import unified_diff
from . import worktrees

MAX_FILE = 256 * 1024  # larger files are listed without a diff


def position(session_id: str) -> tuple[int, str | None]:
    """This moment, for session_changes(since=...)."""
    record = worktrees.find(session_id)
    return checkpoints.recorded(session_id), worktrees.snapshot(record) if record is not None else None


def session_changes(session_id: str, since: tuple[int, str | None] | None = None) -> list[dict]:
    """In a worktree git knows them all. Elsewhere they are those that the edit
    tools have changed: files changed through bash are missing, as they are for undo.

    Two conversations may share a folder. What the other one did to a file that
    both edited is then in both diffs, and `changed_since` says so.

    since: only what is different from that position()."""
    edits, tree = since or (0, None)
    record = worktrees.find(session_id)
    if record is not None:
        return [change for path, before in worktrees.changes(record, tree) if (change := _compare(path, before))]
    changes = []
    for path, (before, ours) in checkpoints.changed_files(session_id, edits).items():
        change = _compare(path, before, ours)
        if change:
            changes.append(change)
    return changes


def _compare(path: str, before: bytes | None, ours: bytes | None = None) -> dict | None:
    """ours: what the conversation left in the file, if that is known."""
    file = Path(path)
    try:
        if file.is_symlink():
            after = os.fsencode(os.readlink(file))  # as git sees it, not the file it points to
        elif not file.exists():
            after = None
        elif file.stat().st_size > MAX_FILE:
            after = False
        else:
            after = file.read_bytes()
    except OSError:
        return None
    if before == after:
        return None
    change = {
        "path": path.encode("utf-8", "replace").decode(), "diff": None,
        "status": "added" if before is None else "deleted" if after is None else "modified",
        "changed_since": ours is not None and after != ours,
    }
    if after is not False and len(before or b"") <= MAX_FILE:
        with contextlib.suppress(UnicodeDecodeError):
            change["diff"] = unified_diff((before or b"").decode(), (after or b"").decode(), change["path"])
    return change
