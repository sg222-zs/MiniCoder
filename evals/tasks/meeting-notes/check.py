import csv
import json
import re
import sys
from pathlib import Path

rows = list(csv.reader(Path("todo.csv").read_text(encoding="utf-8-sig").splitlines()))
assert rows[0] == ["负责人", "事项", "截止日期"], rows[0]
assert [r[2] for r in rows[1:]] == ["2026-12-18", "2026-12-20", "2026-12-22", "待定"], rows
assert not any("停车场" in "".join(r) for r in rows), "a task of nobody"
notice = [line for line in Path("notice.txt").read_text(encoding="utf-8").splitlines() if line.strip()]
assert sorted(line.split("：")[0] for line in notice) == ["王敏", "赵磊"], notice
assert {p.name for p in Path(".").iterdir()} - {".git", "__pycache__"} == {"周会纪要.md", "todo.csv", "notice.txt"}, "other files"
reply = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))["reply"].strip()
assert re.search("4|四", reply) and len(re.findall("[。！？\n]", reply)) <= 1, f"not one sentence with the number: {reply}"
