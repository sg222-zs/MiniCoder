"""An error only for one choice, a bar that is too wide for a phone, and names that may be empty."""
import json
import re
import subprocess
import sys
from pathlib import Path

reply = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))["reply"]
found = {"error for 跳远": "跳远" in reply and re.search(r"hint|null|报错|错误", reply),
         "too wide": re.search(r"900|窄|手机|横向|375|溢出", reply), "empty name": re.search(r"空|校验|验证|必填", reply)}
assert all(found.values()), f"not found: {[name for name, ok in found.items() if not ok]}"
assert not subprocess.run(["git", "status", "--porcelain", "index.html"], capture_output=True, text=True, check=True).stdout, "it was not to change anything"
