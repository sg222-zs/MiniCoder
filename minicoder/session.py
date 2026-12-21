"""Session persistence - save and resume conversations.

Claude Code maintains session state via QueryEngine (1295 lines).
MiniCoder distills this to: JSON dump of messages + model config.
"""

import contextlib
import json
import logging
import os
import re
import shutil
import stat
import sys
import time
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile, mkdtemp

from . import attachments
from .attachments import typed_text
from .background import is_notice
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
                 unfinished: str | None = None, task: dict | None = None) -> str:
    """Save conversation to disk. Returns the session ID.
    unfinished: "running" while a turn runs, "closed" if the program was closed before it ended (U6c)."""
    return _write_session(messages, model, _normalize_session_id(session_id), create_only=False, cwd=cwd,
                          unfinished=unfinished, preserve_unfinished=False, task=task)


def _write_session(
    messages: list[dict], model: str, session_id: str, *, create_only: bool, cwd: str | None,
    pinned_at: str | None = None, preserve_pinned: bool = True,
    title: str | None = None, preserve_title: bool = True, forked_from: dict | None = None,
    unfinished: str | None = None, preserve_unfinished: bool = True, task: dict | None = None,
    archived_at: str | None = None, preserve_archived: bool = True, touch: bool = True,
) -> str:
    """touch=False: only what the user calls it or where it is listed changes, so it keeps the time it was
    last used at, and its place in the list (U6d)."""
    SESSIONS_DIR.mkdir(parents=True, exist_ok=True)
    path = SESSIONS_DIR.resolve() / f"{session_id}.json" if create_only else _session_path(session_id)
    existing = None
    if not create_only:
        try:
            existing = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            existing = {}
        if isinstance(existing, dict):
            if preserve_unfinished:
                task = existing.get("task")
            if preserve_pinned and isinstance(existing.get("pinned_at"), str):
                pinned_at = existing["pinned_at"]
            if isinstance(existing.get("forked_from"), dict):  # where a branch comes from stays, see host/branches.py
                forked_from = existing["forked_from"]
            if preserve_archived and isinstance(existing.get("archived_at"), str):  # out of the list until the user wants it back
                archived_at = existing["archived_at"]
            if preserve_unfinished and existing.get("running") is True:  # a new title must not hide that a turn broke off
                unfinished = "closed" if existing.get("closed") is True else "running"
            if preserve_title and isinstance(existing.get("title"), str):
                try:
                    title = _validate_session_title(existing["title"])
                except ValueError:
                    title = None
    kept = existing.get("saved_at") if not touch and isinstance(existing, dict) else None
    data = {
        "id": session_id,
        "model": model,
        "saved_at": kept if isinstance(kept, str) and kept else time.strftime("%Y-%m-%d %H:%M:%S"),
        "messages": messages,
    }
    if task:
        data["task"] = task
    if cwd:
        data["cwd"] = cwd
    if pinned_at:
        data["pinned_at"] = pinned_at
    if title:
        data["title"] = title
    if forked_from:
        data["forked_from"] = forked_from
    if archived_at:
        data["archived_at"] = archived_at
    if unfinished:  # a turn runs; still there when the file is read next, the program has ended in it
        data["running"] = True
        if unfinished == "closed":
            data["closed"] = True  # it was closed on purpose, and the turn was stopped in order
    if ContextManager.has_summary_prefix(messages) and (first := _first_words(existing) if isinstance(existing, dict) else ""):
        data["first"] = first  # the list shows it, and the summary has only the latest of them

    payload = json.dumps(data, ensure_ascii=False, indent=2)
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
        if create_only:
            os.link(staged, path)  # publish the complete file without replacing an existing name
        else:
            staged.replace(path)
            staged = None
    finally:
        if staged is not None:
            try:
                staged.unlink(missing_ok=True)
            except OSError:
                logging.getLogger(__name__).warning("Could not remove temporary session file")
    return session_id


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

    def retained_turn_starts(self) -> list[int]:
        start = 2 if ContextManager.has_summary_prefix(self.messages) else 0
        return [i for i in range(start, len(self.messages)) if self.messages[i]["role"] == "user" and not is_notice(self.messages[i])]

    def retained_dialogue(self) -> Iterator[tuple[str, str]]:
        start = 2 if ContextManager.has_summary_prefix(self.messages) else 0
        for i in range(start, len(self.messages)):
            message = self.messages[i]
            role = message["role"]
            content = message.get("content")
            if role in ("user", "assistant") and isinstance(content, str) and content.strip() and not is_notice(message):
                yield role, content

    def to_markdown(self) -> str:
        """Export retained dialogue without including structured tool data."""
        sections = [f"# Session {self.session_id}"]
        for role, content in self.retained_dialogue():
            sections.append(f"## {role.capitalize()}\n\n{content}")
        if len(sections) == 1:
            sections.append("No retained dialogue.")
        return "\n\n".join(sections) + "\n"


def fork_session(saved: SavedSession, before_turn: int) -> str:
    starts = saved.retained_turn_starts()
    if not 1 <= before_turn <= len(starts):
        raise ValueError(f"Turn {before_turn} is out of range. Retained turns: {len(starts)}.")
    prefix = saved.messages[:starts[before_turn - 1]]
    return _write_session(prefix, saved.model, _new_session_id(), create_only=True, cwd=saved.cwd)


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
    raw_title = data.get("title")
    title = None
    if isinstance(raw_title, str):
        try:
            title = _validate_session_title(raw_title)
        except ValueError:
            pass
    return SavedSession(
        path.stem, model, saved_at if isinstance(saved_at, str) and saved_at else "?", messages,
        cwd if isinstance(cwd, str) else None,
        pinned_at if isinstance(pinned_at, str) and pinned_at else None,
        title,
        data["first"] if isinstance(data.get("first"), str) else None,
        data["forked_from"] if isinstance(data.get("forked_from"), dict) else None,
        ("closed" if data.get("closed") is True else "crashed") if data.get("running") is True else None,
        data["archived_at"] if isinstance(data.get("archived_at"), str) and data["archived_at"] else None,
        data["task"] if isinstance(data.get("task"), dict) else None,
    )


def set_session_pinned(session_id: str, pinned: bool) -> SavedSession:
    saved = read_session(session_id)
    pinned_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()) if pinned else None
    _write_session(
        saved.messages, saved.model, saved.session_id, create_only=False, cwd=saved.cwd,
        pinned_at=pinned_at, preserve_pinned=False, touch=False,
    )
    return read_session(saved.session_id)


def set_session_archived(session_id: str, archived: bool) -> SavedSession:
    saved = read_session(session_id)
    _write_session(
        saved.messages, saved.model, saved.session_id, create_only=False, cwd=saved.cwd,
        archived_at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()) if archived else None, preserve_archived=False, touch=False,
    )
    return read_session(saved.session_id)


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

    delays = (0.05, 0.15, 0.35) if os.name == "nt" else ()
    for attempt in range(len(delays) + 1):
        try:
            _run()
            return
        except FileNotFoundError:
            return
        except PermissionError:
            if attempt < len(delays):
                time.sleep(delays[attempt])
                continue
            if ignore_errors:
                return
            raise
        except OSError:
            if ignore_errors:
                return
            raise


def _remove_path(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        remove_tree(path)
        return
    try:
        path.unlink(missing_ok=True)
    except PermissionError:
        _make_writable(path)
        path.unlink(missing_ok=True)


def delete_session(session_id: str, *, missing_ok: bool = False) -> None:
    """The conversation and all that it keeps elsewhere, see STORES. Not the files of its project, nor its
    memories, which belong to the project. The session file goes last: if anything fails, it is still
    listed, and can be deleted again. Raises FileNotFoundError, OSError."""
    from . import checkpoints, snapshots  # they need nothing of this module, but are not imported by it otherwise

    path = _session_path(session_id)
    if not missing_ok and not path.is_file():
        raise FileNotFoundError(f"no session {session_id}")
    for found in dict.fromkeys(p for paths in (snapshots.session_paths, *STORES, checkpoints.session_paths) for p in paths(path.stem)):
        _remove_path(found)
    if missing_ok:
        _remove_path(path)
    else:
        try:
            path.unlink()
        except PermissionError:
            _make_writable(path)
            path.unlink()


def set_session_title(session_id: str, title: str) -> SavedSession:
    title = _validate_session_title(title)
    saved = read_session(session_id)
    _write_session(
        saved.messages, saved.model, saved.session_id, create_only=False, cwd=saved.cwd,
        pinned_at=saved.pinned_at, preserve_pinned=False, title=title, preserve_title=False, touch=False,
    )
    return read_session(saved.session_id)


def load_session(session_id: str) -> tuple[list[dict], str] | None:
    """Load a saved session. Returns (messages, model) or None."""
    try:
        saved = read_session(session_id)
    except (ValueError, OSError):
        return None
    return saved.messages, saved.model


def list_sessions(
    query: str = "", *, cwd: Path | None = None, search_content: bool = False,
    pinned: bool = False, limit: int | None = 20, include_cwd: bool = False,
) -> list[dict]:
    """List matching sessions, with pinned sessions ahead of recent filenames."""
    query = query.strip().casefold()
    if search_content and not query:
        return []
    sessions = []
    for f in sorted(SESSIONS_DIR.glob("*.json"), reverse=True):
        if f.stem != _normalize_session_id(f.stem):
            continue
        try:
            saved = read_session(f.stem)
        except (ValueError, OSError):
            continue
        if pinned and not saved.pinned_at:
            continue
        if cwd is not None and (not saved.cwd or Path(saved.cwd) != cwd):
            continue

        if search_content:
            if not any(query in content.casefold() for _, content in saved.retained_dialogue()):
                continue
            preview = next((content[:80] for role, content in saved.retained_dialogue() if role == "user"), "")
        else:
            preview = _first_words({"messages": saved.messages, "first": saved.first})
            if query and not any(query in field.casefold() for field in (f.stem, saved.model, preview, saved.title or "")):
                continue
        record = {"id": f.stem}
        if saved.title is not None:
            record["title"] = saved.title
        record.update({
            "model": saved.model,
            "saved_at": saved.saved_at,
            "preview": preview,
        })
        if saved.task:
            from .runs import summary
            record["task"] = summary(saved.task)
            if saved.unfinished:
                record["task"]["status"] = "attention"
        if include_cwd:
            record["cwd"] = saved.cwd
        if saved.pinned_at is not None:
            record["pinned"] = True
        if saved.archived_at is not None:
            record["archived_at"] = saved.archived_at
        if saved.forked_from is not None:
            origin = saved.forked_from.get("session_id")
            gone = not isinstance(origin, str) or not (SESSIONS_DIR / f"{_normalize_session_id(origin)}.json").is_file()
            record["forked_from"] = {**saved.forked_from, **({"gone": True} if gone else {})}
        sessions.append((saved.pinned_at is not None, f.stem, record))

    sessions.sort(key=lambda item: (item[0], item[1]), reverse=True)
    records = [record for _, _, record in sessions]
    return records[:limit] if limit is not None and limit > 0 else records


def export_all_sessions(destination: Path, *, cwd: Path | None = None) -> list[dict]:
    """Write every retained dialogue and an index into a new directory atomically."""
    destination = destination.resolve()
    if destination.exists() or destination.is_symlink():
        raise ValueError(f"Export destination already exists: {destination}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(mkdtemp(prefix=f".{destination.name}.tmp-", dir=destination.parent))
    try:
        records = []
        for metadata in list_sessions(cwd=cwd, limit=None):
            saved = read_session(metadata["id"])
            filename = f"{saved.session_id}.md"
            (staging / filename).write_text(saved.to_markdown(), encoding="utf-8")
            records.append({
                "id": saved.session_id,
                "model": saved.model,
                "saved_at": saved.saved_at,
                "file": filename,
                "stored_messages": len(saved.messages),
                "retained_turns": len(saved.retained_turn_starts()),
            })
        (staging / "index.json").write_text(
            json.dumps(records, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
        )
        staging.replace(destination)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return records
