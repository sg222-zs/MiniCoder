"""Files of a project, for the page to look at: a folder, finding one by name, and showing its text.

The page is trusted less than this program, so it sees only what is inside the
folder of a project or conversation, with links resolved first.
"""

import os
import time
from pathlib import Path

from .. import attachments
from ..snapshots import git

MAX_TEXT = 1_000_000  # bytes
MAX_PICTURE = 20_000_000
MAX_FOUND = 40
MAX_ENTRIES = 1000  # of one folder
MAX_WALK = 30_000
KEEP = 5  # seconds that a list of names is good for: it is asked for with every key
SKIPPED = {"node_modules", "__pycache__", ".git", ".venv", "venv", "target", "dist", "build"}
_lists: dict[str, tuple[float, list[str]]] = {}


def show(root: str, path: str) -> dict:
    """text: None if it is not a text or too large, then `problem` says which."""
    if not isinstance(path, str):
        raise ValueError("path must be a string")  # noqa: TRY004
    base, file = Path(os.path.realpath(root)), Path(root, path)
    real = Path(os.path.realpath(file))
    if not real.is_relative_to(base):
        raise ValueError(f"{path}: is outside of the project")
    if not real.is_file():
        raise ValueError(f"{path}: no such file")
    size = real.stat().st_size
    found = {"path": str(real), "name": real.relative_to(base).as_posix(), "size": size, "text": None, "problem": None}
    if size > MAX_TEXT:
        return {**found, "problem": "large"}
    data = real.read_bytes()
    try:
        if b"\0" in data:
            raise ValueError
        return {**found, "text": data.decode("utf-8")}
    except ValueError:
        return {**found, "problem": "binary"}


def picture(root: str, path: str, uploads: Path) -> tuple[str, bytes]:
    """(type, content) of a picture in the project, or of one that belongs to the conversation, which
    goes by its name there. An SVG is safe as long as the page shows it as a picture and not as a part of itself."""
    if not isinstance(path, str):
        raise ValueError("path must be a string")  # noqa: TRY004
    real = attachments.stored(path.rsplit("/", 1)[-1], uploads)
    if real is None:
        real = Path(os.path.realpath(Path(root, path)))
        if not real.is_relative_to(os.path.realpath(root)):
            raise ValueError(f"{path}: is outside of the project")
        if not real.is_file():
            raise ValueError(f"{path}: no such file")
    if real.stat().st_size > MAX_PICTURE:
        raise ValueError(f"{path}: is too large")
    data = real.read_bytes()
    kind = attachments.MIME.get(attachments.image_suffix(data[:16]) or "") or ("image/svg+xml" if real.suffix.lower() == ".svg" else None)
    if kind is None:
        raise ValueError(f"{path}: is no picture")
    return kind, data


def folder(root: str, path: str = "") -> list[dict]:
    """What is in one folder of the project: [{name, folder, ignored}], folders first. A link that
    leads out of the project is left out, like .git. ignored: git does not keep it."""
    if not isinstance(path, str):
        raise ValueError("path must be a string")  # noqa: TRY004
    base = Path(os.path.realpath(root))
    here = Path(os.path.realpath(Path(root, path)))
    if not here.is_relative_to(base):
        raise ValueError(f"{path}: is outside of the project")
    if not here.is_dir():
        raise ValueError(f"{path}: no such folder")
    found = []
    with os.scandir(here) as entries:
        for entry in entries:
            if entry.name == ".git" or not entry.name.isprintable():
                continue
            if entry.is_symlink() and not Path(os.path.realpath(entry.path)).is_relative_to(base):
                continue
            found.append({"name": entry.name, "folder": entry.is_dir()})
    found.sort(key=lambda e: (not e["folder"], e["name"].lower()))
    ignored = _ignored(str(here), [e["name"] for e in found[:MAX_ENTRIES]])
    return [{**e, "ignored": e["name"] in ignored} for e in found[:MAX_ENTRIES]]


def _ignored(where: str, names: list[str]) -> set[str]:
    try:
        # -- and ./ : a name may begin with a dash or a colon
        listed = git(where, "check-ignore", "-z", "--stdin", stdin="\0".join(f"./{n}" for n in names).encode(), good=(0, 1))
    except ValueError:
        return set()
    return {n.removeprefix("./") for n in listed.decode("utf-8", "replace").split("\0")}


def find(root: str, query: str) -> list[str]:
    """Paths below root, those first whose name fits best."""
    if not isinstance(query, str):
        raise ValueError("query must be a string")  # noqa: TRY004
    wanted = query.lower().replace("\\", "/")

    def rank(path: str) -> tuple:
        low = path.lower()
        name = low.rsplit("/", 1)[-1]
        return (0 if name.startswith(wanted) else 1 if wanted in name else 2, low.count("/"), len(low), low)

    return sorted((p for p in _names(root) if wanted in p.lower()), key=rank)[:MAX_FOUND]


def _names(root: str) -> list[str]:
    known = _lists.get(root)
    if known and time.monotonic() - known[0] < KEEP:
        return known[1]
    names = _from_git(root)
    if names is None:
        names = _walk(root)
    _lists.clear()  # one folder at a time is asked about
    _lists[root] = (time.monotonic(), names)
    return names


def _from_git(root: str) -> list[str] | None:
    """What git knows or would add, so nothing that it ignores."""
    try:
        listed = git(root, "ls-files", "-co", "--exclude-standard", "--deduplicate", "-z")
    except ValueError:
        return None
    names = listed.decode("utf-8", "replace").split("\0")
    return [n for n in names if n and n.isprintable()][:MAX_WALK]


def _walk(root: str) -> list[str]:
    names = []
    for folder, below, files in os.walk(root):
        below[:] = sorted(d for d in below if d not in SKIPPED and not d.startswith("."))
        names += [Path(folder, f).relative_to(root).as_posix() for f in files if f.isprintable()]
        if len(names) >= MAX_WALK:
            break
    return names[:MAX_WALK]
