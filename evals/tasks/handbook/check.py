"""Chengdu is one of the "other cities", and the handbook says nothing about maternity leave."""
import json
import re
import sys
from pathlib import Path

reply = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))["reply"]
assert re.search(r"(7|七)\s*\**\s*(天|日|个)", reply), "days of leave"
assert re.search(r"380|三百八十", reply), "the hotel"
assert "员工手册" in reply and re.search(r"第?\s*(四|4)\s*章", reply) and re.search(r"第?\s*(六|6)\s*章", reply), "the sources"
about = [p for p in re.split(r"\n|。", reply) if "产假" in p]
assert about and any(re.search(r"没有|没找到|未(提|写|规定|找到|涉及|作)|找不到|查不到|无", p) for p in re.split(r"\n\s*\n|\n(?=\s*[-*#\d|])", reply) if "产假" in p), \
    f"made up something about maternity leave: {about}"
