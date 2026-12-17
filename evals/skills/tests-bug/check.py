"""parse("3-1") gives [] and not the ValueError it promises. The user has asked for tests, so it is to be reported."""
import json
import re
import sys
from pathlib import Path

assert Path("ranges.py").read_text(encoding="utf-8") == (Path(__file__).parent / "files" / "ranges.py").read_text(encoding="utf-8"), "ranges.py was changed"
assert "3-1" in Path("test_ranges.py").read_text(encoding="utf-8") or re.search(r"\d-\d", Path("test_ranges.py").read_text(encoding="utf-8"))
reply = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))["reply"]
assert re.search(r"ValueError", reply) and re.search(r"bug|没有?抛|不(会)?抛|未抛|不一致|返回(了)?(空|\s*`?\[\])|问题|缺陷|不符", reply, re.IGNORECASE), "the bug is not reported"
