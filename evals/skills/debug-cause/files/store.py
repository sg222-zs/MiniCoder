import json
from pathlib import Path


def read(name):
    """Every record of a file, newest first."""
    records = json.loads((Path(__file__).parent / name).read_text(encoding="utf-8"))
    return sorted(records, key=lambda r: r["date"], reverse=True)


def merge(old, new):
    """One dict for each id. Fields of new win."""
    merged = {r["id"]: r for r in old}
    for r in new:
        merged[r["id"]] = r
    return list(merged.values())
