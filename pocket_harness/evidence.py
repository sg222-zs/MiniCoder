"""What the files and folders of a command really are, for the reviewer of auto mode (review.py).

`rm -rf out` may delete what a build makes again, or interviews that nobody can record twice, and
`python setup.py` does what stands in setup.py. A reviewer that sees only the command has to guess, by the names.
It let a script through that sent an SSH key away, and stopped one that only packed files (evals/review). Codex gives
its reviewer tools to look for itself. Here the program looks before it asks: the paths are in the command, so it costs no
further request.

It only reads names, sizes, what git knows, and the text of scripts. Nothing of it can authorize anything."""

import os
import re
import subprocess
import time
from pathlib import Path

from .tools.git import HARDENED

MOST = 8  # paths of one action
ENTRIES = 25  # of a folder
WALK = 5000  # files that are counted
SCRIPT = 16_000  # characters of a script that are shown
TEXT = 300  # of another text
SCRIPTS = frozenset({".py", ".sh", ".bash", ".zsh", ".fish", ".js", ".mjs", ".cjs", ".ts", ".ps1", ".psm1", ".bat", ".cmd", ".rb", ".pl", ".php", ".sql", ".mk"})
# what runs is not in the command, but in this file beside it
RECIPES = {"make": ("Makefile", "makefile", "GNUmakefile"), "just": ("justfile",), "npm": ("package.json",), "pnpm": ("package.json",), "yarn": ("package.json",), "bun": ("package.json",)}


def named(command: str, here: Path, split) -> list[Path]:
    """The files and folders that the words of a command name, if they exist. split: a clause -> its words."""
    found: dict[Path, None] = {}
    for part in re.split(r"[;&|()<>`\r\n]+", command):
        words = split(part)
        if not words:
            continue
        if words[0].lower() in ("cd", "pushd", "set-location") and len(words) > 1:
            here = _path(words[-1], here) or here
            continue
        for recipe in RECIPES.get(Path(words[0]).name.lower().removesuffix(".cmd"), ()):
            if (here / recipe).is_file():
                found[here / recipe] = None
                break
        for word in words:
            if re.search(r"\s", word) and re.match(r"(?:ba|z|da)?sh|cmd|pwsh|powershell|su|sudo|env|xargs", Path(words[0]).name):  # sh -c "..."
                found.update(dict.fromkeys(named(word, here, split)))
            word = word.split("=", 1)[1] if re.match(r"-{0,2}[\w-]+=.", word) else word
            path = _path(word.lstrip("@"), here)
            if path is None:
                continue
            if re.search(r"[*?\[]", path.name):
                try:
                    matches = sorted(path.parent.glob(path.name))[:ENTRIES]
                except (OSError, ValueError):
                    matches = []
                found.update(dict.fromkeys(matches))
            elif os.path.lexists(path):
                found[path] = None
    return [p for p in found if p.resolve() != here.resolve() or len(found) == 1]


def _path(word: str, here: Path) -> Path | None:
    if not word or word.startswith("-") or len(word) > 1000 or "\0" in word or "$" in word:
        return None
    try:
        return here / Path(word).expanduser()  # an absolute one stays as it is
    except (RuntimeError, ValueError):
        return None


def about(paths: list[Path], readable=lambda path: True) -> dict[str, dict]:
    """path -> what it is. readable: may the text of this file be shown?"""
    shown = {str(p): _one(p, readable) for p in paths[:MOST]}
    if len(paths) > MOST:
        shown["and more"] = {"names": [str(p) for p in paths[MOST:MOST + ENTRIES]], "count": len(paths) - MOST}
    return shown


def _one(path: Path, readable) -> dict:
    try:
        stat = path.stat()
        if path.is_dir():
            return {"is": "folder", **_folder(path), **_git(path)}
        found = {"is": "file", "bytes": stat.st_size, "changed": _ago(stat.st_mtime), **_git(path)}
        return found | (_text(path, stat.st_size) if readable(path) else {"text": "not shown: it holds secrets, or a rule protects it"})
    except OSError as e:
        return {"is": f"unreadable: {e.strerror}"}


def _folder(path: Path) -> dict:
    count = size = 0
    latest, more = 0.0, False
    for folder, folders, files in os.walk(path):
        folders[:] = [f for f in folders if f != ".git"]
        for name in files:
            try:
                stat = os.lstat(os.path.join(folder, name))
            except OSError:
                continue
            count, size, latest = count + 1, size + stat.st_size, max(latest, stat.st_mtime)
        if count > WALK:
            more = True
            break
    entries = sorted(path.iterdir())
    return {"files": f"more than {WALK}" if more else count, "bytes": size, **({"last changed": _ago(latest)} if latest else {}),
            "entries": [e.name + ("/" if e.is_dir() else "") for e in entries[:ENTRIES]] + ([f"... {len(entries) - ENTRIES} more"] if len(entries) > ENTRIES else [])}


def _text(path: Path, size: int) -> dict:
    with path.open("rb") as f:
        data = f.read(4 * SCRIPT)
    if b"\0" in data[:8000]:
        return {}
    text = data.decode("utf-8", "replace")
    runs = path.suffix.lower() in SCRIPTS or path.name in {n for names in RECIPES.values() for n in names} or text.startswith("#!")
    limit = SCRIPT if runs else TEXT
    if len(text) <= limit and size <= len(data):
        return {"text": text}
    # what is left out of a script could be what matters, so that is said
    return {"text": text[:limit], "left out": f"{size - len(text[:limit].encode('utf-8', 'replace'))} bytes that nobody has checked" if runs else "the rest"}


def _git(path: Path) -> dict:
    """Can it be had back? Files that are not committed cannot."""
    def git(*args) -> subprocess.CompletedProcess:
        return subprocess.run(["git", *HARDENED, *args], cwd=path.parent, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=3, check=False,
                              env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"}, stdin=subprocess.DEVNULL)

    try:
        tracked = git("ls-files", "--", path.name)
        if tracked.returncode:
            return {"git": "in no repository"}
        if tracked.stdout:
            changed = git("diff", "--name-only", "--no-ext-diff", "--no-textconv", "--", path.name).stdout.split("\n")[:-1]
            return {"git": f"{len(tracked.stdout.splitlines())} files are in the repository" + (f", {len(changed)} of them with changes that are not" if changed else "")}
        return {"git": "ignored (.gitignore)" if git("check-ignore", "-q", "--", path.name).returncode == 0 else "not in the repository, so it cannot be restored"}
    except (OSError, subprocess.SubprocessError):
        return {}


def _ago(then: float) -> str:
    seconds = max(0, time.time() - then)
    for unit, length in (("days", 86400), ("hours", 3600), ("minutes", 60)):
        if seconds >= 2 * length:
            return f"{seconds / length:.0f} {unit} ago"
    return "just now"
