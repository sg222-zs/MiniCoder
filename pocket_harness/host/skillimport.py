"""Skills from a folder of this computer or from GitHub (1.3).

A skill tells the model what to do, and may bring scripts along. So the user reads it first, as with
what comes with a project (trust.py). In two steps, so that what is installed is what was read:

    look    copies what the source has into a folder of its own, and says what is there
    install takes the chosen ones from that copy, never from the source again

Links are left out, and names that lead out of the folder: they would bring in other files of this
computer. Nothing of a skill runs here.
"""

import os
import re
import secrets
import shutil
import tarfile
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterator
from pathlib import Path, PurePosixPath

from .. import skills
from ..session import remove_tree
from ..trust import MAX_FILES

MAX_SKILLS = 60  # shown at once
MAX_BYTES = 20_000_000  # of one skill
MAX_LOOKED_AT = 20_000  # files of a folder: somebody has picked their home
MAX_DOWNLOAD = 100_000_000
MAX_UNPACKED = 500_000_000
TIMEOUT = 30
LEAVE_OUT = {".git", "node_modules", "__pycache__", ".venv", "venv"}
GITHUB = re.compile(r"(?:(?:https?://)?(?:www\.)?github\.com/)?([\w.-]+)/([\w.-]+?)(?:\.git)?"
                    r"(?:/(?:tree|blob)/([^/?#]+)(?:/([^?#]*))?)?/?(?:[?#].*)?")

# one file of the source: its path in it, its size, whether it can be run, and how to copy it to a path
File = tuple[PurePosixPath, int, bool, Callable[[Path], None]]


class Import:
    """What the user is looking at. One at a time: the next look lets go of the one before."""

    def __init__(self):
        self._look_id, self._copy = "", None
        self._found: dict[str, skills.Skill] = {}

    def forget(self) -> None:
        if self._copy is not None:
            self._copy.cleanup()
        self._look_id, self._copy, self._found = "", None, {}

    def look_in_folder(self, path: str) -> dict:
        root = Path(path).resolve()
        if not root.is_dir():
            raise ValueError("no such folder")
        return self._look(root.name, _files_of_folder(root))

    def look_on_github(self, address: str) -> dict:
        match = GITHUB.fullmatch(address.strip()) if isinstance(address, str) else None
        if match is None or {match[1], match[2]} & {".", ".."}:
            raise ValueError("this is no address of a GitHub repository")
        owner, repo, ref, below = match[1], match[2], match[3] or "HEAD", urllib.parse.unquote(match[4] or "").strip("/")
        below = below.removesuffix(skills.MANIFEST).strip("/")
        with tempfile.TemporaryFile() as archive:
            _download(f"https://codeload.github.com/{owner}/{repo}/tar.gz/{ref}", archive)
            try:
                with tarfile.open(fileobj=archive, mode="r:gz") as tar:
                    return self._look(repo, _files_of_archive(tar, PurePosixPath(below)))
            except (tarfile.TarError, EOFError) as e:
                raise ValueError(f"the download is damaged: {e}") from e

    def _look(self, name: str, files: Iterator[File]) -> dict:
        """name: of a skill that lies at the top of the source."""
        self.forget()
        files = list(files)
        # a SKILL.md below another skill belongs to that one
        roots: list[PurePosixPath] = []
        for root in sorted((path.parent for path, *_ in files if path.name == skills.MANIFEST), key=lambda p: len(p.parts)):
            if not any(root.is_relative_to(r) for r in roots):
                roots.append(root)
        if not roots:
            raise ValueError("there is no SKILL.md in it")
        if len(roots) > MAX_SKILLS:
            raise ValueError(f"there are {len(roots)} skills in it, more than {MAX_SKILLS}: name the folder of one")
        self._copy, self._look_id = tempfile.TemporaryDirectory(prefix="pocket-harness-skills-", ignore_cleanup_errors=True), secrets.token_hex(8)
        taken = {s.name: s.source for folder, source in ((skills.BUILTIN_DIR, "builtin"), (skills.USER_AGENTS_DIR, "user"), (skills.USER_SKILLS_DIR, "user"))
                 for s in skills.scan_dir(folder, source)}
        shown, skipped = [], []
        for n, root in enumerate(sorted(roots)):
            target = Path(self._copy.name) / str(n) / (root.name or name)
            own = [f for f in files if f[0].is_relative_to(root)]
            where = str(root / skills.MANIFEST)
            if len(own) > MAX_FILES or sum(f[1] for f in own) > MAX_BYTES:
                skipped.append({"path": where, "source": "user", "reason": "too_much"})
                continue
            for path, _, runs, copy in own:
                to = target.joinpath(*path.relative_to(root).parts)
                to.parent.mkdir(parents=True, exist_ok=True)
                copy(to)
                to.chmod(0o755 if runs else 0o644)
            read = skills._read_skill(target / skills.MANIFEST, "user")
            if isinstance(read, dict):
                skipped.append({"path": where, "source": "user", **read})
                continue
            if read.name in self._found:
                skipped.append({"path": where, "source": "user", "reason": "shadowed", "name": read.name, "by": "user"})
                continue
            self._found[read.name] = read
            exists = (skills.USER_SKILLS_DIR / read.name).exists()
            shown.append({"name": read.name, "description": read.description, "by_model": read.by_model, "path": str(read.path),
                          "taken": "user" if exists else taken.get(read.name), "text": read.path.read_text(encoding="utf-8"),
                          "files": [{"path": str(f[0].relative_to(root)), "size": f[1]} for f in own if f[0] != root / skills.MANIFEST]})
        return {"look": self._look_id, "skills": shown, "skipped": skipped}

    def install(self, look: str, names: list[str]) -> list[str]:
        """Those of the user's own skills have to go first: nothing is replaced."""
        if self._copy is None or look != self._look_id:
            raise ValueError("this look at the skills is over: look again")
        if not isinstance(names, list) or not names or not all(isinstance(n, str) and n in self._found for n in names):
            raise ValueError("choose from the skills that were found")
        targets = {name: skills.USER_SKILLS_DIR / name for name in dict.fromkeys(names)}
        own = {s.name for folder in (skills.USER_AGENTS_DIR, skills.USER_SKILLS_DIR) for s in skills.scan_dir(folder, "user")}
        for name, target in targets.items():
            if target.exists() or name in own:
                raise ValueError(f"there is a skill {name} already")
        made = []
        try:
            for name, target in targets.items():
                made.append(target)
                shutil.copytree(self._found[name].directory, target)
        except OSError:
            for target in made:
                remove_tree(target, ignore_errors=True)
            raise
        self.forget()
        return list(targets)


def _files_of_folder(root: Path) -> Iterator[File]:
    seen = 0
    for folder, below, names in os.walk(root):
        below[:] = sorted(d for d in below if d not in LEAVE_OUT)
        for name in sorted(names):
            seen += 1
            if seen > MAX_LOOKED_AT:
                raise ValueError("there are too many files in it: choose the folder of the skill")
            file = Path(folder) / name
            if file.is_symlink() or not file.is_file():
                continue
            stat = file.stat()
            yield (PurePosixPath(file.relative_to(root).as_posix()), stat.st_size, bool(stat.st_mode & 0o100),
                   lambda to, file=file: shutil.copyfile(file, to))


def _files_of_archive(tar: tarfile.TarFile, below: PurePosixPath) -> Iterator[File]:
    unpacked = 0
    for member in tar:
        unpacked += member.size
        if unpacked > MAX_UNPACKED:
            raise ValueError("the repository is too large")
        path = PurePosixPath(*PurePosixPath(member.name).parts[1:])  # without the folder that GitHub puts around it
        if not member.isreg() or not path.parts or any(p == ".." or re.search(r"[\\:]", p) for p in path.parts) or LEAVE_OUT & set(path.parts):
            continue
        if path.is_relative_to(below):
            yield path.relative_to(below), member.size, bool(member.mode & 0o100), lambda to, member=member: _unpack(tar, member, to)


def _unpack(tar: tarfile.TarFile, member: tarfile.TarInfo, to: Path) -> None:
    with tar.extractfile(member) as source, to.open("wb") as target:
        shutil.copyfileobj(source, target)


def _download(url: str, to) -> None:
    request = urllib.request.Request(urllib.parse.quote(url, safe=":/%"), headers={"User-Agent": "pocket-harness"})
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            while data := response.read(1 << 16):
                if to.tell() + len(data) > MAX_DOWNLOAD:
                    raise ValueError("the repository is too large")
                to.write(data)
    except urllib.error.HTTPError as e:
        raise ValueError("GitHub has no such public repository or branch" if e.code == 404 else f"GitHub answered with an error ({e.code})") from e
    except OSError as e:
        raise ValueError(f"GitHub could not be reached: {e}") from e
    to.seek(0)
