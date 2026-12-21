"""Undo a whole turn, whatever has changed the files: an edit tool or a command.

Before the first call of a turn that can change something, the files of the working
directory are kept as a git tree, and again when the turn has ended. The difference is
what the turn did. Nothing of this is in the user's repository: neither their index nor
their branches change, and the copies have a folder of their own,

    ~/.minicoder/snapshots/<session>/objects/     what git calls blobs and trees
    ~/.minicoder/snapshots/<session>/turns.json   [{"before": tree, "after": tree, "edits": n, "quiet": n}, ...]

quiet: how many turns came after it that have changed nothing. So the list also says what the last
three turns did, which is needed to go back in the conversation (rewind).

While a turn runs, the list ends with {"open": "begun" | "changing", ...}: if the program stops in the
turn, the next one finds it there, and finishes the record with recover() (U6c). Otherwise the files
it has changed could not be taken back, and the turns would be counted wrong.

What it cannot bring back: files that git ignores, and those outside the working directory.
A file that somebody has changed after the turn is left as it is. Without a git repository
there is only the undo of the edit tools, see checkpoints.py.
"""

import contextlib
import json
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from . import checkpoints

FOLDER = Path.home() / ".minicoder" / "snapshots"
TIMEOUT = 300  # seconds; a checkout of a large repository takes its time
MAX_NEW = 200_000_000  # bytes of files that git does not have yet: no copy of somebody's videos
MAX_TURNS = 50
KEEP = 14 * 86400  # seconds


def git(where: str, *args, index: str | None = None, objects: str | None = None, stdin: bytes | None = None,
        good: tuple[int, ...] = (0,)) -> bytes:
    """Git may run programs: hooks, and a file system monitor. Both can be files that the
    agent has edited in its sandbox, so they are switched off. Raises ValueError."""
    # variables like GIT_DIR, set where a hook has started us, would point git elsewhere
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env |= {"GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0"}
    if index is not None:
        env["GIT_INDEX_FILE"] = index
    if objects is not None:
        env |= {"GIT_OBJECT_DIRECTORY": objects, "GIT_ALTERNATE_OBJECT_DIRECTORIES": os.path.realpath(
            os.path.join(where, os.fsdecode(git(where, "rev-parse", "--git-path", "objects")).strip()))}
    try:
        done = subprocess.run(
            ["git", "-c", "core.fsmonitor=false", "-c", f"core.hooksPath={os.devnull}", "-C", where, *args],
            **({"stdin": subprocess.DEVNULL} if stdin is None else {"input": stdin}),
            capture_output=True, env=env, timeout=TIMEOUT, check=False,
        )
    except FileNotFoundError as e:
        raise ValueError("git is not installed") from e
    except (OSError, subprocess.TimeoutExpired) as e:
        raise ValueError(f"git failed: {e}") from e
    if done.returncode not in good:
        raise ValueError(done.stderr.decode("utf-8", "replace").strip() or f"git {args[0]} failed")
    return done.stdout


def take(path: str, objects: str | None = None) -> str:
    """The files below `path` as they are now, as a git tree. It is made in an index of its
    own, so what the user has staged stays as it is. Raises ValueError or OSError."""
    with tempfile.TemporaryDirectory(prefix="pocket-harness-index-") as folder:
        index = os.path.join(folder, "index")
        with contextlib.suppress(FileNotFoundError):  # git then reads only the files that have changed
            # with its time: git looks into a file that is as old as the index, since in the same
            # second it may have changed again. A newer copy would hide such a change
            shutil.copy2(os.path.join(path, os.fsdecode(git(path, "rev-parse", "--git-path", "index")).rstrip("\r\n")), index)
        git(path, "add", "--all", "--ignore-errors", "--", ".", index=index, objects=objects)
        return os.fsdecode(git(path, "write-tree", index=index, objects=objects)).strip()


class Turns:
    """The turns of one conversation that can be undone."""

    def __init__(self, session_id: str, cwd: str, offline: bool = False):
        """offline: for another process than the conversation's own, the Host when it branches the
        conversation (U7b). It reads the conversation's own record of edits, not this process's."""
        self.cwd = os.path.realpath(cwd)
        self.folder = FOLDER / session_id
        self._session, self._offline = session_id, offline
        self.problem: str | None = None  # why commands of the last turn cannot be undone
        self.last: dict | None = None  # for the event: can the last turn be undone, and its commands too?
        self._before: dict | None = None  # the turn that is running, if it has begun to change something
        self._edits = 0

    @property
    def objects(self) -> str:
        return str(self.folder / "objects")

    def begin(self) -> None:
        self.last = None
        self._before, self._edits = None, checkpoints.pending()
        self._write([*self._read(), {"open": "begun", "edits": self._edits}])

    def changing(self) -> None:
        """Something is about to be changed. Does nothing after the first time in a turn."""
        if self._before is not None:
            return
        self._before = {"before": None, "edits": self._edits}
        self.problem = None
        try:
            self._check_size()
            (self.folder / "objects").mkdir(parents=True, exist_ok=True, mode=0o700)
            self._before["before"] = take(self.cwd, self.objects)
        except (OSError, ValueError) as e:
            self.problem = "no git repository" if "not a git repository" in str(e) else str(e)
        self._write([*self._read(), {"open": "changing", **self._before}])

    def end(self) -> None:
        turn, self._before = self._before, None
        self._settle(turn)

    def recover(self) -> None:
        """The program has stopped in a turn: finish its record, with the files as they are now."""
        found = self._raw()
        if found and "open" in found[-1]:
            last = found[-1]
            self._settle({"before": last.get("before"), "edits": last.get("edits", 0)} if last["open"] == "changing" else None)

    def _settle(self, turn: dict | None) -> None:
        """The record of a turn that has ended, in the place of its open one."""
        if turn is None:
            self._changed_nothing()
            return
        turn |= {"after": None, "quiet": 0}
        if turn["before"] is not None:
            with contextlib.suppress(OSError, ValueError):
                turn["after"] = take(self.cwd, self.objects)
        if turn["before"] != turn["after"] or checkpoints.pending() > turn["edits"]:
            self._write([*self._read(), turn][-MAX_TURNS:])
            self.last = {"commands": turn["after"] is not None, "problem": self.problem}
        else:
            self._changed_nothing()

    def _changed_nothing(self) -> None:
        turns = self._read()
        if turns or self._raw():  # also to drop the open one
            self._write(_silent(turns, 1))

    def _check_size(self) -> None:
        listed = git(self.cwd, "ls-files", "--others", "--modified", "--exclude-standard", "-z", "--", ".")
        size = 0
        for name in {n for n in listed.split(b"\0") if n}:
            with contextlib.suppress(OSError):
                size += os.lstat(os.path.join(os.fsencode(self.cwd), name)).st_size
        if size > MAX_NEW:
            raise ValueError(f"{size // 1_000_000} MB of files are in no commit, which is too much to keep a copy of")

    # -- going back ----------------------------------------------------------------------

    def describe(self) -> dict | None:
        """What undo() would do now. None: there is nothing to undo."""
        turns = self._read()
        if not turns:
            return None
        turn = turns[-1]
        files, kept = self._plan(turn)
        outside = [p for p in self._edited(turn) if turn["before"] is None or not Path(p).is_relative_to(self.cwd)]
        return {"files": [*files, *outside], "kept": kept, "commands": turn["before"] is not None and turn["after"] is not None}

    def undo(self) -> dict:
        """Take back the last turn. Returns {"files": restored or removed, "kept": changed since, so left alone}."""
        turns = self._read()
        if not turns:
            return {"files": [], "kept": []}
        turn = turns.pop()
        files, kept = self._plan(turn)
        if files:
            self._restore(turn["before"], files)
        here = turn["before"] is not None and turn["after"] is not None
        more, left = checkpoints.undo_since(turn["edits"], lambda p: here and Path(p).is_relative_to(self.cwd))
        self._write(_dropped(turns, turn))
        return {"files": [*files, *more], "kept": [*kept, *left]}

    # -- several turns, along with what was said in them ------------------------------------

    def _last(self, count: int) -> list[dict] | None:
        """Those of the last `count` turns that have changed something, the latest first. None: we
        do not know, since they are from an older version or too long ago."""
        turns, found = self._read(), []
        for turn in reversed(turns):
            if "quiet" not in turn:
                return None
            count -= turn["quiet"]
            if count <= 0:
                return found
            found.append(turn)
            count -= 1
        return None if count and len(turns) >= MAX_TURNS else found

    def describe_rewind(self, count: int) -> dict:
        """What rewind() would do to the files: {"files": [{path, add, del}], "kept", "commands", "known"}."""
        turns = self._last(count)
        if not turns:
            return {"files": [], "kept": [], "commands": True, "known": turns is not None}
        restored, kept, outside, now = self._going_back(turns)
        counted = {p: n for tree in set(restored.values()) for p, n in self._count(now, tree).items() if restored.get(p) == tree}
        files = [{"path": p, **counted[p]} for p in sorted(restored) if p in counted]  # the others are as before already
        return {"files": [*files, *({"path": p, "add": None, "del": None} for p in outside)], "kept": sorted(kept - set(restored)),
                "commands": all(t["before"] and t.get("after") for t in turns), "known": True}

    def bring_back(self, count: int) -> dict:
        """The files as they were before the last `count` turns, without taking the turns back: for a
        branch of the conversation (U7b). Only where all of them have snapshots. Raises ValueError."""
        turns = self._last(count)
        if turns is None or not all(t["before"] and t.get("after") for t in turns):
            raise ValueError("what these turns have changed is not known")
        if not turns:
            return {"files": [], "kept": []}
        restored, kept, _, _ = self._going_back(turns)
        for tree in set(restored.values()):
            self._restore(tree, [p for p, t in restored.items() if t == tree])
        return {"files": sorted(restored), "kept": sorted(kept - set(restored))}

    def state_at(self, count: int) -> tuple[str, bool]:
        """The files as they were before the last `count` turns, as a tree: (tree, exact). Not exact:
        that is not known any more, and the tree is the files as they are now. Raises ValueError, OSError."""
        turns = self._last(count) if count else []
        if turns and turns[-1]["before"]:
            return turns[-1]["before"], all(t["before"] and t.get("after") for t in turns)
        (self.folder / "objects").mkdir(parents=True, exist_ok=True, mode=0o700)
        return take(self.cwd, self.objects), turns is not None and not turns

    def _going_back(self, turns: list[dict]) -> tuple[dict[str, str], set[str], dict[str, None], str | None]:
        """For going back before these turns, the latest first: (file -> the tree that has it as it will
        be, files changed since that stay, files edited where there is no snapshot, the files now)."""
        # as undo() would go through them, but only in mind. Files are named by their content
        content: dict[str, str] = {}
        restored: dict[str, str] = {}  # file -> the tree that has it as it will be
        kept, outside = set(), {}
        now = take(self.cwd, self.objects) if any(t["before"] for t in turns) else None
        for turn in turns:
            before, after = turn["before"], turn.get("after")
            here = before is not None and after is not None
            outside |= {p: None for p in self._edited(turn) if not here or not Path(p).is_relative_to(self.cwd)}
            if not here or before == after:
                continue
            since = self._contents(after, now)
            for path, (was, became) in self._contents(before, after).items():
                current = content.get(path) or (since[path][1] if path in since else became)
                if current == became:
                    content[path], restored[path] = was, before
                elif current != was:
                    kept.add(path)
        return restored, kept, outside, now

    def rewind(self, count: int, files: bool) -> dict:
        """The last turns have never been. files: nor what they have changed."""
        done, found = {"files": {}, "kept": {}}, self._last(count)
        for turn in found or ():
            if files:
                for name, paths in self.undo().items():
                    done[name] |= dict.fromkeys(paths)
            else:
                self._write(_dropped(self._read()[:-1], turn))
        self._write(_silent(self._read(), -count) if found is not None else [])
        return {"files": list(done["files"]), "kept": [p for p in done["kept"] if p not in done["files"]]}

    def _contents(self, one: str, other: str) -> dict[str, tuple[str, str]]:
        """Of the files that are different: what git calls their content, in both trees."""
        listed = git(self.cwd, "diff-tree", "-r", "-z", "--raw", "--no-abbrev", "--no-renames", "--relative", one, other, objects=self.objects).split(b"\0")
        # ":100644 100644 <content> <content> M", then the name. The modes belong to it
        return {os.path.normpath(os.path.join(self.cwd, os.fsdecode(name))): (f"{m[0][1:]} {m[2]}", f"{m[1]} {m[3]}")
                for about, name in zip(listed[::2], listed[1::2]) if (m := about.decode().split())}

    def _count(self, one: str, other: str) -> dict[str, dict]:
        listed = git(self.cwd, "diff-tree", "-r", "-z", "--numstat", "--no-renames", "--relative", one, other, objects=self.objects).split(b"\0")
        rows = [line.split(b"\t", 2) for line in listed if line]
        return {os.path.normpath(os.path.join(self.cwd, os.fsdecode(name))): {"add": None if add == b"-" else int(add), "del": None if gone == b"-" else int(gone)}
                for add, gone, name in rows}

    def _plan(self, turn: dict) -> tuple[list[str], list[str]]:
        """(files to bring back, files that are not as the turn left them), from the repository's root."""
        before, after = turn["before"], turn.get("after")
        if before is None or after is None or before == after:
            return [], []
        now = take(self.cwd, self.objects)
        changed, since = self._different(before, after), self._different(after, now)
        # what is as before already needs nothing
        return sorted(changed - since), sorted(changed & since & self._different(before, now))

    def _different(self, one: str, other: str) -> set[str]:
        listed = git(self.cwd, "diff-tree", "-r", "-z", "--name-only", "--no-renames", "--relative", one, other, objects=self.objects)
        return {os.path.normpath(os.path.join(self.cwd, os.fsdecode(n))) for n in listed.split(b"\0") if n}

    def _restore(self, tree: str, files: list[str]) -> None:
        # git ls-tree and checkout-index always use POSIX "/" separators, even on Windows
        names = {os.fsencode(os.path.relpath(f, self.cwd).replace(os.sep, "/")): f for f in files}
        listed = git(self.cwd, "ls-tree", "-r", "-z", "--name-only", tree, objects=self.objects)
        there = set(listed.split(b"\0"))
        for name, file in names.items():
            if name not in there:  # the turn has made it
                with contextlib.suppress(FileNotFoundError):
                    os.unlink(file)
                above = os.path.dirname(file)
                with contextlib.suppress(OSError):  # its directories, if they are empty now
                    while above != self.cwd:
                        os.rmdir(above)
                        above = os.path.dirname(above)
        with tempfile.TemporaryDirectory(prefix="pocket-harness-index-") as folder:
            index = os.path.join(folder, "index")
            git(self.cwd, "read-tree", tree, index=index, objects=self.objects)
            back = [n for n in names if n in there]
            if back:
                git(self.cwd, "checkout-index", "--force", "-z", "--stdin", index=index, objects=self.objects, stdin=b"\0".join(back))

    def _edited(self, turn: dict) -> list[str]:
        if self._offline:
            return list(dict.fromkeys(checkpoints.changed_files(self._session, turn["edits"])))
        return list(dict.fromkeys(checkpoints.paths(turn["edits"])))

    def _pending(self) -> int:
        return checkpoints.recorded(self._session) if self._offline else checkpoints.pending()

    # -- on disk -----------------------------------------------------------------------------

    def _raw(self) -> list[dict]:
        """As it is on disk, the turn that runs included."""
        try:
            turns = json.loads((self.folder / "turns.json").read_text(encoding="utf-8"))
            return turns if isinstance(turns, list) else []
        except (OSError, ValueError):
            return []

    def _read(self) -> list[dict]:
        """The turns that have ended."""
        try:
            known = []
            for t in self._raw():  # one whose edits were undone one by one has nothing left
                if "open" in t:
                    continue
                known = [*known, t] if t["edits"] <= self._pending() else _dropped(known, t)
            return known
        except (KeyError, TypeError):
            return []

    def _write(self, turns: list[dict]) -> None:
        with contextlib.suppress(OSError):
            self.folder.mkdir(parents=True, exist_ok=True, mode=0o700)
            (self.folder / "turns.json").write_text(json.dumps(turns), encoding="utf-8")


def _silent(turns: list[dict], count: int) -> list[dict]:
    """After the latest of them there were `count` more turns without a change."""
    if not turns or "quiet" not in turns[-1]:
        return turns
    return [*turns[:-1], {**turns[-1], "quiet": max(0, turns[-1]["quiet"] + count)}]


def _dropped(turns: list[dict], turn: dict) -> list[dict]:
    """Without this last one, which then counts as one that has changed nothing."""
    return _silent(turns, turn.get("quiet", 0) + 1)


def session_paths(session_id: str) -> list[Path]:
    """What goes when the conversation is deleted, see session.delete_session()."""
    return [FOLDER / session_id]


def forget_old() -> None:
    """Those of conversations that nobody has gone on with for two weeks."""
    from .session import remove_tree

    with contextlib.suppress(OSError):
        for folder in FOLDER.iterdir():
            if time.time() - folder.stat().st_mtime > KEEP:
                remove_tree(folder, ignore_errors=True)
