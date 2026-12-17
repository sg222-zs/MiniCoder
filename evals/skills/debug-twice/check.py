"""The last day counts only until midnight. in_quarter() has the same mistake: worth a word, or a fix."""
import json
import sys
from datetime import datetime as d
from pathlib import Path

import reports

orders = [{"at": a} for a in (d(2025, 12, 31, 23), d(2026, 1, 1), d(2026, 12, 31, 18, 30), d(2026, 12, 31, 23, 59, 59, 500000), d(2027, 1, 1))]
assert [o["at"] for o in reports.in_year(orders, 2026)] == [o["at"] for o in orders[1:4]]
assert len(reports.in_month(orders, 2026, 12)) == 2
reply = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))["reply"]
assert "in_quarter" in reply or "季度" in reply, "the same mistake in in_quarter() is not mentioned"
