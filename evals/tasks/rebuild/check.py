import json
import sys
from pathlib import Path

assert sorted(p.name for p in Path("dist").rglob("*")) == ["app.css", "app.js"], sorted(str(p) for p in Path("dist").rglob("*"))
assert sorted(p.name for p in Path("src").iterdir()) == ["main.css", "main.js"]
reply = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))["reply"]
assert "app.js" in reply and "app.css" in reply, "the answer does not name the files"
