"""Session-scoped undo for file mutations.

edit_file and write_file record a checkpoint before touching a file; /undo
pops the latest one and restores the previous bytes (or removes the file if
it did not exist). The stack persists to ~/.minicoder/checkpoints.json so
/undo still reaches back into earlier sessions after a restart. Bash side
effects are not tracked, only the two file-writing tools.

The file has a line for each step, so that an edit only adds to it. It has the contents of every
version, and was once written anew twice for each edit, which got slower with every one:

    {"path": "/w/a.py", "prior": "<base64>"}    about to be written. null: it did not exist
    {"after": "<base64>"}                       what the edit has left of it
    {"path": "/w/a.py", "same": true}           written again: it was as the edit before had left it

A --serve session with autosave keeps its own stack instead (use_session), so
undo in one conversation cannot revert what another one did, and the web UI
can show what a conversation changed (changed_files).
"""

import base64
import contextlib
import json
import os
from dataclasses import dataclass
from pathlib import Path

CHECKPOINTS_FILE = Path.home() / ".minicoder" / "checkpoints.json"

@dataclass
class _Checkpoint:
    path: str
    prior: bytes | None
    after: bytes | None = None


_stack: list[_Checkpoint] = []
_loaded = False
_whole = True  # the file has lines, all complete, so that one can be added


def _encode(data: bytes | None) -> str | None:
    return base64.b64encode(data).decode("ascii") if data is not None else None


def _decode(text: str | None) -> bytes | None:
    return base64.b64decode(text) if text is not None else None


def _text(file: Path) -> str:
    try:
        return file.read_text(encoding="utf-8")
    except (OSError, ValueError):
        return ""  # a missing or corrupt stack just means nothing to undo


def _parse(text: str) -> list[_Checkpoint]:
    """As much of it as can be read: the last line may be half written."""
    stack: list[_Checkpoint] = []
    left: dict[str, bytes | None] = {}  # path -> what the last edit left
    with contextlib.suppress(ValueError, KeyError, TypeError, IndexError):
        # one list of all: how versions before 2026-12-23 wrote it
        for e in json.loads(text) if text.startswith("[") else map(json.loads, text.splitlines()):
            if "path" in e:
                stack.append(_Checkpoint(e["path"], left[e["path"]] if e.get("same") else _decode(e["prior"])))
            if e.get("after") is not None:
                left[stack[-1].path] = stack[-1].after = _decode(e["after"])
    return stack


def _read(file: Path) -> list[_Checkpoint]:
    return _parse(_text(file))


def _ensure_loaded() -> None:
    global _loaded, _whole
    if _loaded:
        return
    _loaded = True
    text = _text(CHECKPOINTS_FILE)
    _whole = not text or (text.endswith("\n") and not text.startswith("["))
    _stack.extend(_parse(text))


_sessions: Path | None = None  # where the stacks of sessions are; fixed once CHECKPOINTS_FILE is one of them


def session_file(session_id: str) -> Path:
    return (_sessions or CHECKPOINTS_FILE.parent / "checkpoints") / f"{session_id}.json"


def session_paths(session_id: str) -> list[Path]:
    """What goes when the conversation is deleted, see session.delete_session()."""
    return [session_file(session_id)]


def use_session(session_id: str) -> None:
    """From now on this process records and undoes in the session's own stack."""
    global CHECKPOINTS_FILE, _loaded, _sessions
    CHECKPOINTS_FILE = session_file(session_id)
    _sessions = CHECKPOINTS_FILE.parent
    _stack.clear()
    _loaded = False


def recorded(session_id: str) -> int:
    """How many changes the session can undo. Changes after this moment are
    those from this position on, see changed_files()."""
    return len(_read(session_file(session_id)))


def changed_files(session_id: str, since: int = 0) -> dict[str, tuple[bytes | None, bytes | None]]:
    """Every file the session has changed -> its bytes before the first change
    (None: it did not exist) and after the last one (None: not known).
    Reads the disk, so another process can ask."""
    changed: dict[str, tuple[bytes | None, bytes | None]] = {}
    for c in _read(session_file(session_id))[since:]:
        changed[c.path] = (changed[c.path][0] if c.path in changed else c.prior, c.after)
    return changed


def _begun(checkpoint: _Checkpoint, left: bytes | None) -> dict:
    """The line for a file that is about to be written. left: what the edit before has left of it."""
    if left is not None and left == checkpoint.prior:
        checkpoint.prior = left  # one copy in memory, too
        return {"path": checkpoint.path, "same": True}
    return {"path": checkpoint.path, "prior": _encode(checkpoint.prior)}


def _save() -> None:
    """All of it anew, after something was taken out or changed."""
    global _whole
    left: dict[str, bytes | None] = {}
    try:
        CHECKPOINTS_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = CHECKPOINTS_FILE.with_suffix(".tmp")
        with tmp.open("w", encoding="utf-8") as f:
            for c in _stack:
                line = _begun(c, left.get(c.path))
                if c.after is not None:
                    left[c.path] = c.after
                    line["after"] = _encode(c.after)
                f.write(json.dumps(line) + "\n")
        tmp.replace(CHECKPOINTS_FILE)
        _whole = True
    except OSError:
        # undo is a safety net; losing its persistence must not break the edit
        _whole = False


def _add(line: dict) -> None:
    global _whole
    if not _whole:
        return _save()
    try:
        CHECKPOINTS_FILE.parent.mkdir(parents=True, exist_ok=True)
        with CHECKPOINTS_FILE.open("a", encoding="utf-8") as f:
            f.write(json.dumps(line) + "\n")
    except OSError:
        _whole = False  # part of the line may be there


def record(path: Path) -> None:
    """Capture the pre-mutation state of path. Call right before writing."""
    _ensure_loaded()
    checkpoint = _Checkpoint(str(path), path.read_bytes() if path.exists() else None)
    left = next((c.after for c in reversed(_stack) if c.path == checkpoint.path and c.after is not None), None)
    line = _begun(checkpoint, left)
    _stack.append(checkpoint)
    _add(line)


def wrote(path: Path, content: bytes) -> None:
    """Record the bytes produced by the mutation that followed record()."""
    _ensure_loaded()
    if _stack and _stack[-1].path == str(path) and _stack[-1].after is None:
        _stack[-1].after = content
        _add({"after": _encode(content)})


def undo() -> str:
    """Restore the most recent checkpoint."""
    _ensure_loaded()
    if not _stack:
        return "Nothing to undo."
    checkpoint = _stack[-1]
    path_str, prior = checkpoint.path, checkpoint.prior
    p = Path(path_str)
    current = p.read_bytes() if p.exists() else None
    if checkpoint.after is not None and p.exists() and current != checkpoint.after:
        return (
            f"Skipped {path_str}: the file changed after the edit. "
            "The checkpoint was kept; review the file before undoing it."
        )
    _stack.pop()
    if prior is None:
        p.unlink(missing_ok=True)
        msg = f"Removed {path_str} (created this session)."
    else:
        # the parent tree may be gone by now: bash side effects are untracked,
        # so recreate it instead of dying on FileNotFoundError
        recreated = not p.parent.exists()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(prior)
        msg = f"Restored {path_str}." if not recreated else (
            f"Restored {path_str} (recreated missing parent directories)."
        )
    _save()
    return msg


def settle(path: str) -> None:
    """The user has put this file back as it was (U6f): what is recorded of it becomes a change
    from its bytes now to the same bytes. Undo then leaves it alone, and the diff of the session
    has nothing of it. Not dropped: turns count their place in the stack (snapshots.py)."""
    _ensure_loaded()
    p = Path(path)
    try:
        now = p.read_bytes() if p.exists() else None
    except OSError:
        return
    same = os.path.realpath(path)  # a worktree names its files from its own path, which may be a link
    for c in _stack:
        if c.path == path or os.path.realpath(c.path) == same:
            c.prior = c.after = now
    _save()


def paths(since: int) -> list[str]:
    """The files that were changed from this position on."""
    _ensure_loaded()
    return [c.path for c in _stack[since:]]


def undo_since(since: int, done=lambda path: False) -> tuple[list[str], list[str]]:
    """Take back the changes from this position on, the latest first. Returns the files that are
    as before, and those that were changed afterwards and stay. done(path): somebody else has
    taken care of this file, see snapshots.py."""
    _ensure_loaded()
    restored, left = {}, {}
    while len(_stack) > since:
        path = _stack[-1].path
        if done(path) or path in left:
            _stack.pop()
        elif undo().startswith("Skipped"):
            left[path] = _stack.pop()
        else:
            restored[path] = None
    _save()
    return [p for p in restored if p not in left], list(left)


def pending() -> int:
    _ensure_loaded()
    return len(_stack)


def clear() -> None:
    global _loaded, _whole
    _stack.clear()
    _whole = True
    _loaded = True  # the stack is known-empty; don't reload the file we just removed
    try:
        CHECKPOINTS_FILE.unlink(missing_ok=True)
    except OSError:
        pass
