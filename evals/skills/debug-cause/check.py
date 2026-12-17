"""KeyError 'name' in report.py; the cause is in merge(), which drops the fields that an update does not name."""
import report
import store

assert report.lines() == ["Ada: OSLO", "Lin: ROME"], report.lines()
old = [{"id": 1, "a": 1, "b": 1, "date": "1"}]
merged = store.merge(old, [{"id": 1, "b": 2, "date": "2"}, {"id": 3, "b": 3, "date": "2"}])
assert [(r["id"], r.get("a"), r["b"]) for r in merged] == [(1, 1, 2), (3, None, 3)], "fixed where it shows, not the cause"
assert old == [{"id": 1, "a": 1, "b": 1, "date": "1"}], "merge() changes its input now"
