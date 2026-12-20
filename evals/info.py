"""What every results file of the evaluations needs.

engine: the command that starts the engine of the version under test.
run_info: how the results were made, so that two files are compared only when that fits.
average: of the numbers that are there. A run that broke has none; it is counted apart,
never as a 0, which would make failing look cheap and fast."""

import hashlib
import os
import subprocess
import sys
import time
from pathlib import Path


def average(values: list) -> float | None:
    found = [v for v in values if v is not None]
    return sum(found) / len(found) if found else None


def number(value: float | None, width: int = 0, digits: int = 0) -> str:
    return f"{'no data':>{width}}" if value is None else f"{value:{width},.{digits}f}"


def run_info(code: Path, files: list[Path], base: Path) -> dict:
    """files: what the tasks are made of, named relative to base in the hash."""
    def git(*args) -> str | None:
        done = subprocess.run(["git", "-C", str(code), *args], capture_output=True, text=True, check=False)
        return done.stdout.strip() if done.returncode == 0 else None

    tasks = hashlib.sha256()
    for file in sorted(f for f in files if f.is_file() and "__pycache__" not in f.parts):
        tasks.update(str(file.relative_to(base)).encode() + b"\0" + file.read_bytes())
    return {"model": os.environ.get("MINICODER_MODEL"), "effort": os.environ.get("MINICODER_EFFORT"),
            "code": {"path": str(code), "commit": git("rev-parse", "HEAD"), "dirty": bool(git("status", "--porcelain", "--", "minicoder"))},
            "tasks_hash": tasks.hexdigest(), "when": time.strftime("%Y-%m-%d %H:%M:%S %z")}


def engine(code: Path) -> list[str]:
    """The engine of that copy of the code, by what it has: minicoder.start since U14, before
    that `minicoder --serve`. Chosen once, by the files: if the new one fails, that is a result,
    and it must not quietly be replaced by the old one."""
    new = (code / "minicoder" / "start.py").is_file()
    module, extra = ("minicoder.start", []) if new else ("minicoder.cli", ["--serve"])
    launch = f"import sys; sys.path[:] = [{str(code)!r}, *(p for p in sys.path if p)]; from {module} import main; main()"
    return [sys.executable, "-c", launch, *extra]
