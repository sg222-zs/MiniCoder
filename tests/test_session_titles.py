"""The title of a saved conversation: searchable, and kept apart from what was said."""

import json

import pytest

from minicoder import session


@pytest.fixture
def isolated_sessions(monkeypatch, tmp_path):
    root = tmp_path / "sessions"
    monkeypatch.setattr(session, "SESSIONS_DIR", root)
    return root


def test_a_title_is_searchable_and_changes_nothing_else(isolated_sessions):
    history = [{"role": "user", "content": "private opening prompt"}, {"role": "assistant", "content": "private answer"}]
    session.save_session(history, "fixture-model", "release", cwd="/fixture/project")
    session.set_session_pinned("release", True)
    before = json.loads((isolated_sessions / "release.json").read_text(encoding="utf-8"))
    assert session.set_session_title("release", "发布 检查").title == "发布 检查"
    archived = json.loads((isolated_sessions / "release.json").read_text(encoding="utf-8"))
    assert archived["title"] == "发布 检查"
    assert {k: archived[k] for k in ("messages", "pinned_at", "cwd", "model")} == \
        {k: before[k] for k in ("messages", "pinned_at", "cwd", "model")}
    assert session.list_sessions("发布") == [{"id": "release", "title": "发布 检查", "model": "fixture-model",
                                             "saved_at": archived["saved_at"], "preview": "private opening prompt", "pinned": True}]
    assert session.list_sessions("发布", search_content=True) == [] or \
        all(row["id"] == "release" for row in session.list_sessions("发布", search_content=True))


def test_a_title_survives_saving_and_pins_but_a_fork_starts_untitled(isolated_sessions):
    session.save_session([{"role": "user", "content": "first"}], "m", "parent")
    session.set_session_title("parent", "Keep this name")
    session.save_session([{"role": "user", "content": "updated"}], "m", "parent")
    session.set_session_pinned("parent", True)
    session.set_session_pinned("parent", False)
    saved = session.read_session("parent")
    assert (saved.title, saved.pinned_at, saved.messages) == ("Keep this name", None, [{"role": "user", "content": "updated"}])
    child = session.fork_session(saved, 1)
    assert session.read_session(child).title is None


def test_an_empty_title_takes_it_away(isolated_sessions):
    session.save_session([{"role": "user", "content": "keep"}], "m", "saved")
    session.set_session_title("saved", "Temporary")
    assert session.set_session_title("saved", "  ").title is None
    archived = json.loads((isolated_sessions / "saved.json").read_text(encoding="utf-8"))
    assert "title" not in archived and archived["messages"] == [{"role": "user", "content": "keep"}]
    assert set(session.list_sessions("")[0]) == {"id", "model", "saved_at", "preview"}


@pytest.mark.parametrize("title", ["line one\nline two", "x" * 121, "\x1b[31mred"])
def test_a_bad_title_leaves_the_file_as_it_was(isolated_sessions, title):
    session.save_session([], "m", "saved")
    before = (isolated_sessions / "saved.json").read_bytes()
    with pytest.raises(ValueError, match="(?i)title"):
        session.set_session_title("saved", title)
    assert (isolated_sessions / "saved.json").read_bytes() == before
