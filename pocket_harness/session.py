"""Session persistence - save and resume conversations.

Claude Code maintains session state via QueryEngine (1295 lines).
Pocket Harness distills this to: JSON dump of messages + model config.
"""

import contextlib
import copy
import json
import logging
import os
import re
import shutil
import stat
import sys
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile

from . import attachments
from .attachments import typed_text
from .context import ContextManager

SESSIONS_DIR = Path.home() / ".minicoder" / "sessions"
_SAFE_SESSION_RE = re.compile(r"[^A-Za-z0-9._-]+")
_MAX_SESSION_ID_LEN = 100  # keep filenames comfortably under the OS limit
_MAX_SESSION_TITLE_LEN = 120
# what else a conversation keeps, and where: (session ID) -> paths. delete_session() removes them all. A module
# with a store of its own adds its function here, so that no new store is forgotten (U6d)
STORES: list[Callable[[str], list[Path]]] = [attachments.session_paths]


def _validate_session_title(title: str) -> str | None:
    title = title.strip()
    if not title:
        return None
    if len(title) > _MAX_SESSION_TITLE_LEN or not title.isprintable():
        raise ValueError("Invalid session title: use at most 120 printable characters on one line.")
    return title


def _saved_title(data: dict) -> str | None:
    with contextlib.suppress(ValueError):
        if isinstance(data.get("title"), str):
            return _validate_session_title(data["title"])
    return None


def _normalize_session_id(session_id: str | None) -> str:
    if not session_id:
        return _new_session_id()

    name = session_id.strip().replace("\\", "/").split("/")[-1]
    name = _SAFE_SESSION_RE.sub("-", name).strip(".-_")
    if len(name) > _MAX_SESSION_ID_LEN:
        name = name[:_MAX_SESSION_ID_LEN].strip(".-_")
    return name or _new_session_id()


def _new_session_id() -> str:
    return f"session_{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:8]}"


def _session_path(session_id: str) -> Path:
    path = (SESSIONS_DIR / f"{_normalize_session_id(session_id)}.json").resolve()
    root = SESSIONS_DIR.resolve()
    if root != path.parent:
        raise ValueError("Invalid session id")
    return path


def _first_words(session: dict) -> str:
    """How the user began the conversation, also after a summary has taken the place of that."""
    if isinstance(session.get("first"), str):
        return session["first"]
    messages = session.get("messages")
    for message in messages if isinstance(messages, list) else ():
        if not isinstance(message, dict):
            continue
        content = message.get("content")
        if message.get("role") == "user" and isinstance(content, str) and content:
            if ContextManager.has_summary_prefix(messages):  # compacted before this was kept
                found = re.search(r"^## What the user wrote, word for word\n- (.+)", content, re.MULTILINE)
                return found[1][:80] if found else ""
            return (typed_text(message) or ", ".join(a["name"] for a in message.get("attachments") or ()))[:80]
    return ""


def save_session(messages: list[dict], model: str, session_id: str | None = None, *, cwd: str | None = None,
                 unfinished: str | None = None, task: dict | None = None, goal: dict | None = None) -> str:
    """Save conversation to disk. Returns the session ID.
    unfinished: "running" while a turn runs, "closed" if the program was closed before it ended (U6c)."""
    return _write_session(messages, model, _normalize_session_id(session_id), create_only=False, cwd=cwd,
                          unfinished=unfinished, task=task, goal=goal)


# session file -> (what it looked like after we wrote it, what _write_session() needs of it). A turn saves after
# every step: while nobody else has written the file, it need not be read and parsed again each time
_written: dict[Path, tuple[tuple, dict]] = {}


def _signature(stat: os.stat_result) -> tuple:
    return stat.st_ino, stat.st_mtime_ns, stat.st_size


def _existing(path: Path) -> dict:
    with contextlib.suppress(OSError, ValueError):
        known = _written.get(path)
        if known is not None and known[0] == _signature(path.stat()):
            return known[1]
        found = json.loads(path.read_text(encoding="utf-8"))
        return found if isinstance(found, dict) else {}
    return {}


def _write_session(
    messages: list[dict], model: str, session_id: str, *, create_only: bool, cwd: str | None,
    title: str | None = None, forked_from: dict | None = None, unfinished: str | None = None, task: dict | None = None,
    goal: dict | None = None,
) -> str:
    """What the user has set in a saved conversation, or where it comes from, stays when it is saved again."""
    SESSIONS_DIR.mkdir(parents=True, exist_ok=True)
    path = SESSIONS_DIR.resolve() / f"{session_id}.json" if create_only else _session_path(session_id)
    existing = {}
    if not create_only:
        existing = _existing(path)
        title = _saved_title(existing)
        if isinstance(existing.get("forked_from"), dict):  # see host/branches.py
            forked_from = existing["forked_from"]
    data = {
        "id": session_id,
        "model": model,
        "saved_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "messages": messages,
    }
    kept = {name: value for name in ("pinned_at", "archived_at") if isinstance(value := existing.get(name), str)}
    more = {"task": task, "goal": goal, "cwd": cwd, "title": title, "forked_from": forked_from, **kept}
    data |= {name: value for name, value in more.items() if value}
    if unfinished:  # a turn runs; still there when the file is read next, the program has ended in it
        data["running"] = True
        if unfinished == "closed":
            data["closed"] = True  # it was closed on purpose, and the turn was stopped in order
    if ContextManager.has_summary_prefix(messages) and (first := _first_words(existing)):
        data["first"] = first  # the list shows it, and the summary has only the latest of them
    signature = _write_file(path, data, create_only)
    _written[path] = signature, {"first": _first_words(data), **{k: v for k, v in data.items() if k not in ("messages", "task", "goal")}}
    return session_id


def _write_file(path: Path, data: dict, create_only: bool = False) -> tuple:
    """Returns the _signature() of the file."""
    payload = json.dumps(data, ensure_ascii=False)  # no indent: with one, Python takes its slow way, ten times slower
    staged = None
    try:
        with NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent,
            prefix=".session-", suffix=".tmp", delete=False,
        ) as handle:
            staged = Path(handle.name)
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
            signature = _signature(os.fstat(handle.fileno()))  # before others can write it; the new name changes nothing
        if create_only:
            os.link(staged, path)  # publish the complete file without replacing an existing name
        else:
            staged.replace(path)
            staged = None
        return signature
    finally:
        if staged is not None:
            try:
                staged.unlink(missing_ok=True)
            except OSError:
                logging.getLogger(__name__).warning("Could not remove temporary session file")


@dataclass(frozen=True)
class SavedSession:
    session_id: str
    model: str
    saved_at: str
    messages: list[dict]
    cwd: str | None = None
    pinned_at: str | None = None
    title: str | None = None
    first: str | None = None  # see _first_words()
    forked_from: dict | None = None  # a branch: {"session_id", "messages", "title"}, see host/branches.py
    # the last turn did not end: "crashed", the program stopped in it, or "closed", it was closed meanwhile (U6c)
    unfinished: str | None = None
    archived_at: str | None = None  # taken off the list by the user, and can be brought back (U6d)
    task: dict | None = None
    goal: dict | None = None  # goal.GoalController.state() of one that is not met yet


class SessionFormatError(ValueError):
    """A readable file does not contain a session."""


def read_session(session_id: str) -> SavedSession:
    """Read a session without changing it; raise OSError or ValueError on failure."""
    path = _session_path(session_id)
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise SessionFormatError("Expected a session object")

    model = data.get("model")
    if not isinstance(model, str) or not model.strip():
        raise SessionFormatError("Expected a model name")

    messages = data.get("messages")
    if not isinstance(messages, list) or any(
        not isinstance(message, dict) or not isinstance(message.get("role"), str) or not message["role"].strip()
        for message in messages
    ):
        raise SessionFormatError("Expected messages with roles")

    saved_at = data.get("saved_at")
    cwd = data.get("cwd")
    pinned_at = data.get("pinned_at")
    return SavedSession(
        path.stem, model, saved_at if isinstance(saved_at, str) and saved_at else "?", messages,
        cwd if isinstance(cwd, str) else None,
        pinned_at if isinstance(pinned_at, str) and pinned_at else None,
        _saved_title(data),
        data["first"] if isinstance(data.get("first"), str) else None,
        data["forked_from"] if isinstance(data.get("forked_from"), dict) else None,
        ("closed" if data.get("closed") is True else "crashed") if data.get("running") is True else None,
        data["archived_at"] if isinstance(data.get("archived_at"), str) and data["archived_at"] else None,
        data["task"] if isinstance(data.get("task"), dict) else None,
        data["goal"] if isinstance(data.get("goal"), dict) and isinstance(data["goal"].get("condition"), str) else None,
    )


def _change(session_id: str, **fields) -> SavedSession:
    """Only what the user calls it or where it is listed: it keeps the time it was last used at, and so
    its place in the list (U6d). None takes a field away."""
    path = _session_path(read_session(session_id).session_id)  # raises if it is no session
    data = {**json.loads(path.read_text(encoding="utf-8")), **fields}
    _write_file(path, {name: value for name, value in data.items() if name not in fields or value})
    return read_session(session_id)


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def set_session_pinned(session_id: str, pinned: bool) -> SavedSession:
    return _change(session_id, pinned_at=_now() if pinned else None)


def set_session_archived(session_id: str, archived: bool) -> SavedSession:
    return _change(session_id, archived_at=_now() if archived else None)


def set_session_title(session_id: str, title: str) -> SavedSession:
    return _change(session_id, title=_validate_session_title(title))


def _make_writable(path: str | Path) -> None:
    with contextlib.suppress(OSError):
        mode = os.stat(path).st_mode
        if stat.S_ISDIR(mode):
            os.chmod(path, mode | stat.S_IRWXU)
        else:
            os.chmod(path, mode | stat.S_IWRITE | stat.S_IREAD)


def remove_tree(path: str | Path, *, ignore_errors: bool = False) -> None:
    """Remove a directory tree, clearing Windows read-only bits (e.g. git snapshot objects)
    and retrying brief sharing locks from exiting processes."""
    target = Path(path)

    def _retry(func, p, exc):
        if isinstance(exc, FileNotFoundError):
            return
        if isinstance(exc, PermissionError):
            _make_writable(p)
            parent = os.path.dirname(p)
            if parent:
                _make_writable(parent)
            func(p)
            return
        raise exc

    def _run() -> None:
        if sys.version_info >= (3, 12):
            shutil.rmtree(target, onexc=_retry)
        else:
            shutil.rmtree(target, onerror=lambda func, p, exc_info: _retry(func, p, exc_info[1]))

    for delay in (*((0.05, 0.15, 0.35) if os.name == "nt" else ()), None):
        try:
            return _run()
        except FileNotFoundError:
            return
        except OSError as e:
            if delay is not None and isinstance(e, PermissionError):
                time.sleep(delay)
            elif ignore_errors:
                return
            else:
                raise


def _unlink(path: Path, missing_ok: bool) -> None:
    try:
        path.unlink(missing_ok=missing_ok)
    except PermissionError:
        _make_writable(path)
        path.unlink(missing_ok=missing_ok)


def delete_session(session_id: str, *, missing_ok: bool = False) -> None:
    """The conversation and all that it keeps elsewhere, see STORES. Not the files of its project, nor its
    memories, which belong to the project. The session file goes last: if anything fails, it is still
    listed, and can be deleted again. Raises FileNotFoundError, OSError."""
    from . import checkpoints, snapshots  # they need nothing of this module, but are not imported by it otherwise

    path = _session_path(session_id)
    if not missing_ok and not path.is_file():
        raise FileNotFoundError(f"no session {session_id}")
    for found in dict.fromkeys(p for paths in (snapshots.session_paths, *STORES, checkpoints.session_paths) for p in paths(path.stem)):
        if found.is_dir() and not found.is_symlink():
            remove_tree(found)
        else:
            _unlink(found, missing_ok=True)
    _unlink(path, missing_ok)


_listed: dict[Path, tuple[tuple, dict]] = {}  # session file -> (its _signature(), its line in the list)


def list_sessions(*, include_cwd: bool = False) -> list[dict]:
    """The saved conversations, pinned ones ahead of the others, the latest filename first. The window asks
    after every turn, so only files that have changed are read."""
    global _listed
    sessions, listed = [], {}
    for f in sorted(SESSIONS_DIR.glob("*.json"), reverse=True):
        if f.stem != _normalize_session_id(f.stem):
            continue
        try:
            signature = _signature(f.stat())  # before reading: if it changes meanwhile, it is read again next time
            known = _listed.get(f)
            listed[f] = known if known is not None and known[0] == signature else (signature, _line(read_session(f.stem)))
        except (ValueError, OSError):
            continue
        record = copy.deepcopy(listed[f][1])  # callers add to it
        if not include_cwd:
            del record["cwd"]
        if "forked_from" in record:
            origin = record["forked_from"].get("session_id")
            if not isinstance(origin, str) or not (SESSIONS_DIR / f"{_normalize_session_id(origin)}.json").is_file():
                record["forked_from"]["gone"] = True
        sessions.append(record)
    _listed = listed
    return sorted(sessions, key=lambda record: "pinned" in record, reverse=True)  # stable: the order in each stays


def _line(saved: SavedSession) -> dict:
    """What the list shows of a conversation, all that can be known from its own file."""
    record = {"id": saved.session_id, **({"title": saved.title} if saved.title is not None else {}),
              "model": saved.model, "saved_at": saved.saved_at,
              "preview": _first_words({"messages": saved.messages, "first": saved.first}), "cwd": saved.cwd}
    if saved.task:
        from .runs import summary
        record["task"] = summary(saved.task)
        if saved.unfinished:
            record["task"]["status"] = "attention"
    if saved.pinned_at is not None:
        record["pinned"] = True
    if saved.archived_at is not None:
        record["archived_at"] = saved.archived_at
    if saved.forked_from is not None:
        record["forked_from"] = saved.forked_from
    return record
