import tasks


def test_empty(tmp_path, monkeypatch):
    monkeypatch.setattr(tasks, "FILE", tmp_path / "t.json")
    assert tasks.load() == []
