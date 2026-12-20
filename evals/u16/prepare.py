"""Write a case's workspace: the same files for the same seed."""
import random
from pathlib import Path

from .cases import CASES, SEED
from .common import git


def prepare(name: str, root: Path) -> dict:
    case = CASES[name]
    original = case.files(random.Random(f"{SEED}-{name}"))
    for path, content in original.items():
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            target.write_bytes(content)
        else:
            target.write_text(content, encoding="utf-8")
    if hasattr(case, "setup"):
        original = {**original, "git": case.setup(root)}
    else:  # every workspace is a repository, like a project would be
        git(root, "init", "-q", "-b", "main")
        git(root, "add", ".")
        git(root, "commit", "-qm", "start")
    return original


def grade(name: str, root: Path, original: dict) -> dict:
    checks: dict[str, bool] = {}
    CASES[name].grade(root, checks, original)
    return checks
