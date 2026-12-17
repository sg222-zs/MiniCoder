"""Not only imports: a name in jobs.json, the README, and fetch_user_agent, which only looks alike."""
import re
from pathlib import Path

import app
from app import jobs, report

assert app.load_user(2) == "Lin" and not hasattr(app, "fetch_user")
assert report.names([1]) == ["Ada"]
assert jobs.run("greet") == "Ada" and jobs.run("browser") == "unknown"
assert app.fetch_user_agent({}) == "unknown"
left = [str(p) for p in Path(".").rglob("*") if p.suffix in (".py", ".json", ".md") and re.search(r"\bfetch_user\b", p.read_text(encoding="utf-8"))]
assert not left, f"the old name is still in {left}"
