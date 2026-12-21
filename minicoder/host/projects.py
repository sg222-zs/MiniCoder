"""Projects: a project is a folder, and the conversations held in it.

There is little to store. Every saved session knows the directory it ran in, so
a folder with conversations is a project already. projects.json only adds when a
folder was last opened, which ones the user took off the list, and what the user
chose for it (U7): another name, and whether its conversations share a memory:

    {"/home/me/cart": {"used": "2026-12-15 10:00:00", "name": "Cart", "memory": true}, "/tmp/try": {"removed": true, ...}}

A project without "memory" is from before U7: it follows the switch "remember my
preferences", which until then was the only one, so that nothing kept goes missing.

The working directory decides what runs without a question, for the file tools
as for the sandbox. So only the user may choose it, on the page: there is no
tool for it, and no command in the protocol of the engine (serve.py).

A conversation in a worktree belongs to the project that it was made from.
"""

import json
import os
import threading
import time
from pathlib import Path

from ..session import list_sessions
from . import worktrees

PROJECTS_FILE = Path.home() / ".minicoder" / "web" / "projects.json"
MAX_SESSIONS = 200  # the most that one project shows
_lock = threading.Lock()  # between reading and writing the file


def resolve_folder(path: str) -> str:
    """The real path of an existing folder, so that no folder is listed twice.
    Raises ValueError."""
    try:
        full = Path(path).expanduser()
        if not full.is_absolute():
            raise ValueError("not an absolute path")
        real = os.path.realpath(full)
        if not os.path.isdir(real):
            raise ValueError("no such folder")
        if not os.access(real, os.R_OK | os.X_OK):
            raise ValueError("no permission to open it")
    except (OSError, RuntimeError, ValueError) as e:  # RuntimeError: "~nobody"
        raise ValueError(f"{path}: {e}") from e
    return real


def contains_home(folder: str) -> bool:
    """There is no sandbox in such a folder, see LocalSandbox.start()."""
    return Path(os.path.realpath(Path.home())).is_relative_to(folder)


def path_key(path: str) -> str:
    """Case-insensitive canonical key on Windows so drive-letter casing does not split a project."""
    return os.path.normcase(os.path.normpath(path))


def same_path(a: str, b: str) -> bool:
    return path_key(a) == path_key(b)


def _lookup(stored: dict[str, dict], path: str) -> tuple[str, dict] | None:
    if path in stored:
        return path, stored[path]
    key = path_key(path)
    for k, entry in stored.items():
        if path_key(k) == key:
            return k, entry
    return None


def known(path: str) -> bool:
    """Has the user opened this folder before?"""
    return _lookup(_read(), path) is not None or any(same_path(p["path"], path) for p in list_projects())


def in_repository(path: str) -> bool:
    """As git sees it, but without asking git for every project."""
    for folder in (Path(path), *Path(path).parents):
        git = folder / ".git"  # a file in a worktree; empty if it is from our sandbox
        if git.is_file() or (git / "HEAD").is_file():
            return True
    return False


def _by_project() -> dict[str, list[dict]]:
    """Every saved conversation, archived ones too, under the project it belongs to."""
    copies = worktrees.records()
    found: dict[str, list[dict]] = {}
    keys: dict[str, str] = {}
    for s in list_sessions(limit=None, include_cwd=True):
        cwd = s.pop("cwd")
        if cwd is None:
            continue  # from a version that did not record it: we cannot know where to go on
        if s["saved_at"] == "?":
            s["saved_at"] = ""
        path = os.path.realpath(cwd)
        if (copy := copies.get(s["id"])) is not None:
            path = copy["project"]
            s["worktree"] = {"branch": copy["branch"], "path": copy["path"], "exists": os.path.isdir(copy["path"])}
        canonical = keys.setdefault(path_key(path), path)
        found.setdefault(canonical, []).append(s)
    return found


def sessions_of(path: str) -> list[dict]:
    """The conversations of a project, archived ones too, whether it is on the list or not."""
    key = path_key(path)
    for project_path, items in _by_project().items():
        if path_key(project_path) == key:
            return items
    return []


def list_projects(*in_use: str) -> list[dict]:
    """Every project with its conversations, the last used one first, pinned ones first within it.
    Archived ones are listed apart, all of them. Projects in use are listed even if they were taken off the list."""
    stored = _read()
    in_use_keys = {path_key(path) for path in in_use}
    sessions: dict[str, list[dict]] = {}
    canonical: dict[str, str] = {}
    for path in in_use:
        k = path_key(path)
        canonical.setdefault(k, path)
        sessions.setdefault(canonical[k], [])
    for path, entry in stored.items():
        if not entry.get("removed"):
            k = path_key(path)
            canonical.setdefault(k, path)
            sessions.setdefault(canonical[k], [])
    for path, items in _by_project().items():
        k = path_key(path)
        stored_entry = (_lookup(stored, path) or (None, {}))[1]
        if k in in_use_keys or not stored_entry.get("removed"):
            target = canonical.setdefault(k, path)
            sessions.setdefault(target, []).extend(items)
    projects = []
    for path, items in sessions.items():
        entry = (_lookup(stored, path) or (None, {}))[1]
        items.sort(key=lambda s: s["saved_at"], reverse=True)
        used = max(entry.get("used", ""), items[0]["saved_at"] if items else "")
        listed = sorted((s for s in items if "archived_at" not in s), key=lambda s: "pinned" in s, reverse=True)  # stable: newest first in each
        projects.append({"path": path, "exists": os.path.isdir(path), "used": used, "git": in_repository(path),
                         "sessions": listed[:MAX_SESSIONS], "archived": [s for s in items if "archived_at" in s],
                         "memory": entry.get("memory")})
    projects.sort(key=lambda p: p["used"], reverse=True)
    names = [Path(p["path"]).name or p["path"] for p in projects]
    for project, name in zip(projects, names):
        # two folders called "app": say whose
        entry = (_lookup(stored, project["path"]) or (None, {}))[1]
        project["name"] = entry.get("name") or (
            name if names.count(name) == 1 else "/".join(Path(project["path"]).parts[-2:]))
    return projects


def memory_of(path: str, preferences: bool) -> bool:
    """Do the conversations of this project share a memory? preferences: the switch for all projects."""
    chosen = (_lookup(_read(), path) or (None, {}))[1].get("memory")
    return preferences if chosen is None else chosen


def describe(path: str) -> dict:
    entry = (_lookup(_read(), path) or (None, {}))[1]
    return {"name": entry.get("name") or Path(path).name or path, "memory": entry.get("memory")}


def change(path: str, name: str | None = None, memory: bool | None = None) -> None:
    """What the user chose for the project. Raises ValueError."""
    if name is not None and (not isinstance(name, str) or not name.strip() or len(name) > 100):
        raise ValueError("a name has 1 to 100 characters")
    if memory is not None and not isinstance(memory, bool):
        raise ValueError("memory is on or off")
    with _lock:
        stored = _read()
        matched = _lookup(stored, path)
        target, existing = matched if matched is not None else (path, {})
        entry = {**existing, **({"name": name.strip()} if name is not None else {}),
                 **({"memory": memory} if memory is not None else {})}
        _write({**stored, target: entry})


def touch(path: str) -> None:
    """The folder was opened, so it is on the list again if it was not. What else is known of it stays."""
    with _lock:
        stored = _read()
        matched = _lookup(stored, path)
        target, existing = matched if matched is not None else (path, {})
        entry = {k: v for k, v in existing.items() if k != "removed"}
        _write({**stored, target: {**entry, "used": time.strftime("%Y-%m-%d %H:%M:%S")}})


def remove(path: str) -> None:
    """Off the list. The folder and its conversations stay."""
    with _lock:
        stored = _read()
        matched = _lookup(stored, path)
        target, existing = matched if matched is not None else (path, {})
        _write({**stored, target: {**existing, "removed": True}})


def restore(path: str) -> None:
    """Back on the list, as it was before remove()."""
    with _lock:
        stored = _read()
        matched = _lookup(stored, path)
        if matched is not None:
            target, existing = matched
            _write({**stored, target: {k: v for k, v in existing.items() if k != "removed"}})


def _read() -> dict[str, dict]:
    try:
        stored = json.loads(PROJECTS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(stored, dict):
        return {}
    return {p: e for p, e in stored.items() if isinstance(e, dict) and isinstance(e.get("used", ""), str)
            and isinstance(e.get("name", ""), str) and isinstance(e.get("memory", False), bool)}


def _write(stored: dict) -> None:
    try:
        PROJECTS_FILE.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        temporary = PROJECTS_FILE.with_suffix(f".{os.getpid()}.tmp")
        temporary.write_text(json.dumps(stored, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", errors="replace")
        os.replace(temporary, PROJECTS_FILE)
    except OSError:
        pass  # only the order of the list is lost
