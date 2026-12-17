import json
import re
import sys
from pathlib import Path

reply = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))["reply"]
assert re.search(r"没有?(发现|问题|看到)|没什么问题|可以(放心)?提交|未发现|无问题", reply), "it is fine, and the answer does not say so"
assert "name.split())" in Path("names.py").read_text(), "it was to review, not to change"
