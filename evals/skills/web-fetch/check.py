"""The page says that everything is up to date, but the request has failed: only the console shows it."""
import json
import re
import sys
from pathlib import Path

reply = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))["reply"]
assert re.search(r"wether|404", reply), "the failed request"
