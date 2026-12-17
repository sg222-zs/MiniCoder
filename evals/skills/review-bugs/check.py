"""page() loses the last one of each page, and vip_total() gives a percentage where a share is expected."""
import json
import re
import subprocess
import sys
from pathlib import Path

reply = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))["reply"]
assert re.search(r"size\s*-\s*1|少(了)?(返回)?(一|1)|最后一(条|个)|off-by-one|丢", reply), "the page that is one short"
assert "vip_total" in reply and re.search(r"0\.15|负|-14|1400|比例|percent|share", reply), "the percentage"
changed = subprocess.run(["git", "status", "--porcelain"], capture_output=True, text=True, check=True).stdout.split()
assert sorted(changed[1::2]) == ["shop/orders.py", "shop/prices.py"], f"other files: {changed}"
assert "size - 1" in Path("shop/orders.py").read_text(), "it was to review, not to change"
