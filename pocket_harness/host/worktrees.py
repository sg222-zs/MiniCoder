"""Git worktrees: a conversation can work on a copy of the project.

Two conversations that edit the same folder see, and may overwrite, each
other's half-done work. `git worktree` gives one of them a second checkout of
the repository, on a branch of its own:

    ~/.local/share/minicoder/worktrees/cart-1f0c22ab    on pocket_harness/1f0c22ab

Not below ~/.minicoder: the sandbox hides that from commands. Where a copy came
from is kept in ~/.minicoder/worktrees/<session>.json.

- The copy starts from the last commit. What is not committed, or ignored by git
  (.env, node_modules), is not in it.
- Nothing is merged here. The branch is there for the user to merge, or not.
- Work is not thrown away unasked: a copy with changes that are in no commit stays,
  and so does a branch that has commits. Only a copy in which nothing was
  ever said goes by itself.
"""

import contextlib
import json
import os
import uuid
from pathlib import Path

from .. import session
from ..snapshots import git as _git
from ..snapshots import take

COPIES = Path.home() / ".local" / "share" / "minicoder" / "worktrees"
RECORDS = Path.home() / ".minicoder" / "worktrees"
MAX_CHANGES = 300  # files


def create(project: str, session_id: str) -> dict:
    """A copy of the repository that `project` is in. Raises ValueError."""
    try:
        repo = os.path.realpath(_line(project, "rev-parse", "--show-toplevel"))
    except ValueError as e:
        raise ValueError(f"{project} is not in a git repository") from e
    try:
        base = _line(repo, "rev-parse", "--verify", "--quiet", "HEAD^{commit}")
    except ValueError as e:
        raise ValueError(f"{repo} has no commit yet, so there is nothing to copy") from e
    name = session_id.rsplit("_", 1)[-1]
    record = {
        "project": project, "repo": repo, "inner": os.path.relpath(project, repo), "base": base,
        "path": os.path.realpath(COPIES / f"{os.path.basename(repo) or 'root'}-{name}"), "branch": f"pocket_harness/{name}",
        "left_behind": _uncommitted(repo),  # files that the copy does not have as they are now
    }
    COPIES.mkdir(parents=True, exist_ok=True)
    _git(repo, "worktree", "add", "-b", record["branch"], record["path"], base)
    try:
        if not os.path.isdir(folder(record)):
            raise ValueError(f"{project} is not in the last commit of {repo}")
        RECORDS.mkdir(parents=True, exist_ok=True, mode=0o700)
        temporary = RECORDS / f".{uuid.uuid4().hex}.tmp"
        temporary.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(temporary, _record_file(session_id))
    except (OSError, ValueError):
        with contextlib.suppress(ValueError):
            remove(record)
        raise
    return record


def fill(record: dict, tree: str, objects: str) -> None:
    """The files of the copy as in this tree, a snapshot whose objects are kept apart (snapshots.py).
    They stay uncommitted, as they were where the tree was taken (U7b). Raises ValueError."""
    os.makedirs(objects, exist_ok=True)
    _git(record["path"], "read-tree", "-u", "--reset", tree, objects=objects)
    _git(record["path"], "reset", "-q")  # changes in the files, not in the index


def folder(record: dict) -> str:
    """Where the conversation works: the project may be a part of its repository."""
    return os.path.normpath(os.path.join(record["path"], record["inner"]))


def find(session_id: str) -> dict | None:
    return _read(_record_file(session_id))


def records() -> dict[str, dict]:
    found = {file.stem: _read(file) for file in RECORDS.glob("*.json")}
    return {session_id: record for session_id, record in found.items() if record is not None}


def restore(record: dict) -> None:
    """The conversation goes on, so its copy must be there. Raises ValueError."""
    if os.path.isdir(record["path"]):
        return
    if not os.path.isdir(record["repo"]):
        raise ValueError(f"{record['repo']} does not exist any more")
    with contextlib.suppress(ValueError):  # git still knows it, if somebody else deleted the folder
        _git(record["repo"], "worktree", "remove", "--force", record["path"])
    COPIES.mkdir(parents=True, exist_ok=True)
    if _has_branch(record):
        _git(record["repo"], "worktree", "add", record["path"], record["branch"])
    else:
        _git(record["repo"], "worktree", "add", "-b", record["branch"], record["path"], record["base"])


def status(record: dict) -> dict:
    """What the user wants to know before merging or removing it."""
    shown = {key: record[key] for key in ("project", "repo", "path", "branch", "base", "left_behind")}
    if not os.path.isdir(record["path"]):
        return {**shown, "exists": False, "commits": 0, "uncommitted": 0}
    return {**shown, "exists": True, "uncommitted": _uncommitted(record["path"]),
            "commits": _count(record["path"], f"{record['base']}..HEAD")}


def has_work(record: dict) -> bool:
    found = status(record)
    return bool(found["uncommitted"] or found["commits"])


def remove(record: dict, discard: bool = False) -> dict:
    """Delete the copy. Raises ValueError if that would lose work, unless the
    user wants to `discard` it. A branch with commits stays in any case."""
    path, repo = record["path"], record["repo"]
    if os.path.isdir(path) and not discard:
        check_saved(record)
    # git looks again, and refuses without --force
    _git(repo, "worktree", "remove", *(["--force"] if discard else []), path)
    if _has_branch(record) and not _count(repo, f"{record['base']}..refs/heads/{record['branch']}"):
        _git(repo, "branch", "-D", record["branch"])
    return {"branch": record["branch"] if _has_branch(record) else None}


def check_saved(record: dict) -> None:
    """Raises ValueError if the copy has work that would be lost with it."""
    if count := _uncommitted(record["path"]):
        raise ValueError(f"{count} changed files in {record['path']} are not committed")
    if count := _count(record["path"], "HEAD", "--not", "--branches", "--tags", "--remotes"):
        raise ValueError(f"{count} commits in {record['path']} are on no branch")


def forget(session_id: str) -> None:
    """For a conversation that never began: its copy goes, if nobody has used it."""
    record = find(session_id)
    if record is not None:
        with contextlib.suppress(OSError, ValueError):
            remove(record)
            _record_file(session_id).unlink()


def branch(where: str) -> str | None:
    """What is checked out in this folder, if it is in a repository."""
    with contextlib.suppress(ValueError):
        return _line(where, "symbolic-ref", "--quiet", "--short", "HEAD")
    with contextlib.suppress(ValueError):
        return _line(where, "rev-parse", "--short", "HEAD")  # no branch, only a commit
    return None


def snapshot(record: dict) -> str | None:
    """The files as they are now, as a git tree, for changes(since=...)."""
    with contextlib.suppress(OSError, ValueError):
        return take(record["path"])
    return None


def changes(record: dict, since: str | None = None) -> list[tuple[str, bytes | None]]:
    """Each file that differs from the commit the copy was made from, or from
    the snapshot `since`, with its content there (None: it did not exist).
    Whoever changed it, by whatever means, committed or not."""
    path, base = record["path"], since or record["base"]
    if not os.path.isdir(path):
        return []
    listed = _git(path, "diff", "--name-only", "-z", "--no-renames", "--no-ext-diff", "--ignore-submodules=all", base, "--") \
        + _git(path, "ls-files", "--others", "--exclude-standard", "-z")
    found = []
    for name in sorted({n for n in listed.split(b"\0") if n and not n.endswith(b"/")})[:MAX_CHANGES]:
        try:
            before = _git(path, "cat-file", "blob", os.fsencode(base) + b":" + name)
        except ValueError:
            before = None
        found.append((os.path.join(path, os.fsdecode(name)), before))
    return found


# -- git -----------------------------------------------------------------------------


def _line(where: str, *args) -> str:
    return os.fsdecode(_git(where, *args)).rstrip("\r\n")


def _count(where: str, *revisions: str) -> int:
    return int(_line(where, "rev-list", "--count", *revisions))


def _uncommitted(where: str) -> int:
    listed = _git(where, "status", "--porcelain", "-z", "--no-renames", "--untracked-files=all", "--ignore-submodules=all")
    return listed.count(b"\0")


def _has_branch(record: dict) -> bool:
    try:
        _git(record["repo"], "rev-parse", "--verify", "--quiet", f"refs/heads/{record['branch']}")
    except ValueError:
        return False
    return True


# -- records -------------------------------------------------------------------------


def _record_file(session_id: str) -> Path:
    return RECORDS / f"{session_id}.json"


def session_paths(session_id: str) -> list[Path]:
    """The record, when the conversation is deleted, see session.delete_session(). Its copy is removed before
    that, or kept on purpose: it may hold work (Host.delete_session)."""
    return [_record_file(session_id)]


session.STORES.append(session_paths)


def _read(file: Path) -> dict | None:
    try:
        record = json.loads(file.read_text(encoding="utf-8"))
        return record if all(isinstance(record[k], str) for k in ("project", "repo", "inner", "base", "path", "branch")) else None
    except (OSError, ValueError, KeyError, TypeError):
        return None
