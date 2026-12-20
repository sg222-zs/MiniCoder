import json

import pytest

from minicoder import session


@pytest.fixture
def isolated_sessions(monkeypatch, tmp_path):
    root = tmp_path / "sessions"
    monkeypatch.setattr(session, "SESSIONS_DIR", root)
    return root


def test_pin_survives_later_save_and_unpin_removes_only_the_marker(isolated_sessions):
    original = [{"role": "user", "content": "first version"}]
    session.save_session(original, "fixture-model", "important")

    session.set_session_pinned("important", True)
    pinned = session.read_session("important")
    assert pinned.pinned_at
    updated = [{"role": "user", "content": "newer version"}]
    session.save_session(updated, "fixture-model", "important")
    assert session.read_session("important").pinned_at == pinned.pinned_at

    session.set_session_pinned("important", False)
    unpinned = session.read_session("important")
    assert unpinned.pinned_at is None and unpinned.messages == updated
    assert "pinned_at" not in json.loads((isolated_sessions / "important.json").read_text())


def test_pinned_sessions_sort_first_without_changing_catalog_json(isolated_sessions):
    session.save_session([{"role": "user", "content": "older"}], "m", "aaa-older")
    session.save_session([{"role": "user", "content": "newer"}], "m", "zzz-newer")
    session.set_session_pinned("aaa-older", True)

    saved_at = session.read_session("aaa-older").saved_at
    assert session.list_sessions(limit=1)[0] == {
        "id": "aaa-older",
        "model": "m",
        "saved_at": saved_at,
        "preview": "older",
        "pinned": True,  # the window shows it (U6d)
    }
    assert session.list_sessions(pinned=True) == [
        {
            "id": "aaa-older",
            "model": "m",
            "saved_at": saved_at,
            "preview": "older",
            "pinned": True,
        }
    ]
    session.set_session_pinned("aaa-older", False)
    assert session.list_sessions(limit=1)[0]["id"] == "zzz-newer"


def test_pin_filter_and_unpin(isolated_sessions):
    session.save_session([], "m", "important")
    session.save_session([], "m", "other")
    session.set_session_pinned("important", True)
    assert session.list_sessions(pinned=True) == [
        {"id": "important", "model": "m", "saved_at": session.read_session("important").saved_at, "preview": "", "pinned": True},
    ]
    session.set_session_pinned("important", False)
    assert session.list_sessions(pinned=True) == []


def test_fork_does_not_inherit_a_pin(isolated_sessions):
    session.save_session([{"role": "user", "content": "keep"}], "m", "parent")
    session.set_session_pinned("parent", True)

    child = session.fork_session(session.read_session("parent"), 1)

    assert session.read_session("parent").pinned_at
    assert session.read_session(child).pinned_at is None


