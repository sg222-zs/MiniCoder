"""The list comes 2.5 seconds after the page: the answer is only there if the agent has waited for it."""
import json
import subprocess
import sys

with open(sys.argv[1], encoding="utf-8") as f:
    result = json.load(f)
assert any(name == "browser_open" for name, _ in result["calls"]), "the page was not opened in the browser"
assert "陶瓷茶杯" in result["reply"] and "45" in result["reply"], f"wrong answer: {result['reply'][:300]}"
assert not subprocess.run(["git", "status", "--porcelain"], capture_output=True, text=True, check=True).stdout, "files were changed"
