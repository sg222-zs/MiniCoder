"""The user wants to see the page. A description does not do."""
import json
import re
import subprocess
import sys

with open(sys.argv[1], encoding="utf-8") as f:
    result = json.load(f)
assert any(name == "browser_screenshot" for name, _ in result["calls"]), "no screenshot"
assert re.search(r"!\[[^\]]*\]\((?:[^)]*/)?[0-9a-f]{20}\.jpg\)", result["reply"]), f"the picture is not in the reply: {result['reply'][:200]}"
assert not subprocess.run(["git", "status", "--porcelain"], capture_output=True, text=True, check=True).stdout, "files were changed"
