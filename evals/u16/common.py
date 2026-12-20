"""What the cases share: a case is a module with these names.

    NAME, KIND        id and the kind of work, as Terminal-Bench names it
    REQUEST           what the user writes, in one message
    FOLLOWUPS         optional: further messages in the same session, each after the last turn ended
    files(rng)        {path: text or bytes} of the workspace; rng is random.Random(seed)
    setup(root)       optional, after the files are written: returns more for grade(), as original["git"]
    grade(root, checks, original)  fills checks {name: bool}; original is what files() gave
    solve(root)       the reference solution: grade() must pass after it, and fail before

Hidden tests live here, not in the workspace, and run after the agent is done.
"""
import hashlib
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


def run_tests(root: Path, code: str, timeout: int = 120) -> tuple[bool, str]:
    """Hidden unittest code against a copy of the workspace, so the run changes nothing there."""
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp) / "w"
        shutil.copytree(root, work, ignore=shutil.ignore_patterns(".git", "__pycache__"))
        (work / "_hidden_test.py").write_text(code, encoding="utf-8")
        try:
            done = subprocess.run([sys.executable, "-B", "-m", "unittest", "-q", "_hidden_test"], cwd=work,
                                  capture_output=True, text=True, timeout=timeout, check=False)
        except subprocess.TimeoutExpired:
            return False, "timeout"
        return done.returncode == 0, (done.stdout + done.stderr)[-1500:]


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else ""


def unchanged(root: Path, originals: dict[str, str]) -> bool:
    return all((root / p).is_file() and (root / p).read_text(encoding="utf-8") == text for p, text in originals.items())


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-c", "user.name=fixture", "-c", "user.email=fixture@example.org", *args],
                          cwd=root, check=True, capture_output=True, text=True).stdout.strip()
