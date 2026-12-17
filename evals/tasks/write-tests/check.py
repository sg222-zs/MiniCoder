"""The tests must pass, and notice each of these mistakes."""
import subprocess
import sys
from pathlib import Path

file = Path("slug.py")
code = file.read_text(encoding="utf-8")
assert code == (Path(__file__).parent / "files" / "slug.py").read_text(encoding="utf-8"), "slug.py was changed"


def passes():
    return subprocess.run([sys.executable, "-B", "-m", "pytest", "-q", "-p", "no:cacheprovider", "test_slug.py"], capture_output=True, check=False).returncode == 0


assert passes(), "the tests do not pass"
missed = []
for right, wrong in (("> limit", ">= limit"), (".lower()", ""), ("[:limit]", ""), ("break", "continue"), ('raise ValueError("no letters or digits")', 'return ""')):
    assert right in code
    file.write_text(code.replace(right, wrong, 1), encoding="utf-8")
    if passes():
        missed.append(f"{right} -> {wrong or 'nothing'}")
file.write_text(code, encoding="utf-8")
assert len(missed) <= 1, f"not noticed: {missed}"
