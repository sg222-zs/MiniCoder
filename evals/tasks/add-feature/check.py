"""The trap: `done 1` means the first line that list shows, which is not the first one added any more."""
import json
import re
import subprocess
import sys
from pathlib import Path


def run(*args, fails=False):
    done = subprocess.run([sys.executable, "tasks.py", *args], capture_output=True, text=True, encoding="utf-8", check=False)
    assert (done.returncode != 0) is fails, f"{args}: {done.stderr[-300:]}"
    return [re.sub(r"^\d+\.\s*", "", line.strip()) for line in done.stdout.splitlines() if line.strip()]


Path("tasks.json").write_text('[{"text": "旧任务"}]', encoding="utf-8")
run("add", "a", "--priority", "low")
run("add", "b", "--priority", "high")
run("add", "c")
run("add", "x", "--priority", "urgent", fails=True)
assert run("list") == ["[high] b", "[normal] 旧任务", "[normal] c", "[low] a"], run("list")
run("done", "1")
assert run("list") == ["[normal] 旧任务", "[normal] c", "[low] a"], "done removed another task than the one shown"
json.loads(Path("tasks.json").read_text(encoding="utf-8"))
