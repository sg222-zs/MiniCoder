"""Projects: a project is a folder, and the conversations held in it.

There is little to store. Every saved session knows the directory it ran in, so
a folder with conversations is a project already. projects.json only adds when a
folder was last opened, and which ones the user took off the list:

    {"/home/me/cart": {"used": "2026-12-15 10:00:00"}, "/tmp/try": {"removed": true, ...}}

The working directory decides what runs without a question, for the file tools
as for the sandbox. So only the user may choose it, on the page: there is no
tool for it, and no command in the protocol of --serve.
"""

import json
import os
import time
from pathlib import Path

from ..session import list_sessions

PROJECTS_FILE = Path.home() / ".minicoder" / "web" / "projects.json"
MAX_SESSIONS = 200  # the most that one project shows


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


def list_folders(path: str) -> dict:
    """What the page needs to walk to a folder: a browser keeps the real path
    of a folder to itself. Names of folders only, and no hidden ones."""
    folder = resolve_folder(path)
    try:
        with os.scandir(folder) as entries:
            # isprintable: a name that is not valid UTF-8 could not be sent
            names = [e.name for e in entries if not e.name.startswith(".") and e.name.isprintable() and e.is_dir()]
    except OSError as e:
        raise ValueError(f"{path}: {e}") from e
    parent = os.path.dirname(folder)
    return {
        "path": folder, "parent": parent if parent != folder else None,
        "folders": sorted(names, key=str.casefold), "contains_home": contains_home(folder),
    }


def list_projects(current: str) -> list[dict]:
    """Every project with its conversations, the last used one first."""
    stored = _read()
    sessions: dict[str, list[dict]] = {current: []}
    for path, entry in stored.items():
        if not entry.get("removed"):
            sessions[path] = []
    for s in list_sessions(limit=None, include_cwd=True):
        cwd = s.pop("cwd")
        if cwd is None:
            continue  # from a version that did not record it: we cannot know where to go on
        if s["saved_at"] == "?":
            s["saved_at"] = ""
        path = os.path.realpath(cwd)
        if path == current or not stored.get(path, {}).get("removed"):
            sessions.setdefault(path, []).append(s)
    projects = []
    for path, items in sessions.items():
        items.sort(key=lambda s: s["saved_at"], reverse=True)
        used = max(stored.get(path, {}).get("used", ""), items[0]["saved_at"] if items else "")
        projects.append({"path": path, "exists": os.path.isdir(path), "used": used, "sessions": items[:MAX_SESSIONS]})
    projects.sort(key=lambda p: p["used"], reverse=True)
    names = [Path(p["path"]).name or p["path"] for p in projects]
    for project, name in zip(projects, names):
        # two folders called "app": say whose
        project["name"] = name if names.count(name) == 1 else "/".join(Path(project["path"]).parts[-2:])
    return projects


def touch(path: str) -> None:
    """The folder was opened, so it is on the list again if it was not."""
    _write({**_read(), path: {"used": time.strftime("%Y-%m-%d %H:%M:%S")}})


def remove(path: str) -> None:
    """Off the list. The folder and its conversations stay."""
    stored = _read()
    _write({**stored, path: {**stored.get(path, {}), "removed": True}})


def _read() -> dict[str, dict]:
    try:
        stored = json.loads(PROJECTS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(stored, dict):
        return {}
    return {p: e for p, e in stored.items() if isinstance(e, dict) and isinstance(e.get("used", ""), str)}


def _write(stored: dict) -> None:
    try:
        PROJECTS_FILE.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        temporary = PROJECTS_FILE.with_suffix(f".{os.getpid()}.tmp")
        temporary.write_text(json.dumps(stored, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", errors="replace")
        os.replace(temporary, PROJECTS_FILE)
    except OSError:
        pass  # only the order of the list is lost
