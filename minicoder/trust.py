"""What comes with a project and can make the agent do something: agreed to once.

A repository from somebody else may contain a skill (instructions) or a launch.json
(commands that run outside the sandbox). The first time one of them is used, the user
sees it and says yes. That holds until its content is another one:

    ~/.minicoder/trusted.json    {"/home/me/shop/.minicoder/launch.json": "sha256..."}
"""

import hashlib
import os
from pathlib import Path

from .limits import read_json, write_json

FILE = Path.home() / ".minicoder" / "trusted.json"
MAX_FILES = 500  # of one skill; more is not a skill, and is never taken for known


def fingerprint(path: Path) -> str | None:
    """Of a file, or of everything in a directory. None if it cannot be read."""
    found = hashlib.sha256()
    try:
        files = [path] if path.is_file() else sorted(p for p in path.rglob("*") if p.is_file())
        if len(files) > MAX_FILES:
            return None
        for file in files:
            data = file.read_bytes()
            found.update(f"{file.relative_to(path).as_posix()}\0{len(data)}\0".encode("utf-8", "surrogateescape") + data)
    except OSError:
        return None
    return found.hexdigest()


def known(path: Path) -> bool:
    print_ = fingerprint(path)
    return print_ is not None and read_json(FILE).get(os.path.realpath(path)) == print_


def remember(path: Path) -> None:
    if (print_ := fingerprint(path)) is not None:
        write_json(FILE, {**read_json(FILE), os.path.realpath(path): print_})
