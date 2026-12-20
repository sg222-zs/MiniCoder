"""Saved conversations: listing, searching, forking and exporting them, as functions of the engine.

The command line that used to call them is gone (U14). Forking stays for the
branches of U7b, exporting and searching for a later place in the desktop."""

import json

import pytest

from minicoder import session
from minicoder.context import ContextManager


@pytest.fixture
def saved(monkeypatch, tmp_path):
    root = tmp_path / "sessions"
    monkeypatch.setattr(session, "SESSIONS_DIR", root)
    return root


def archive(root, name, cwd, prompt="release checks"):
    root.mkdir(exist_ok=True)
    path = root / f"{name}.json"
    path.write_text(json.dumps({"model": "local-model", "saved_at": "2026-01-01 12:00:00", "cwd": cwd,
                                "messages": [{"role": "user", "content": prompt}]}), encoding="utf-8")
    return path


# -- listing and searching -----------------------------------------------------------


def test_the_list_shows_the_first_words_and_changes_nothing(saved):
    sid = session.save_session([{"role": "user", "content": "[note] 看上次的结果"},
                                {"role": "assistant", "content": "not shown in a preview"}], "research-model")
    before = (saved / f"{sid}.json").read_bytes()
    row, = session.list_sessions("")
    assert (row["id"], row["model"]) == (sid, "research-model")
    assert "看上次的结果" in row["preview"] and "not shown" not in json.dumps(row)
    assert (saved / f"{sid}.json").read_bytes() == before


@pytest.mark.parametrize("query", ["OLDER-SNAPSHOT", "QWEN-LEGACY", "翻上次"])
def test_a_search_looks_before_the_recent_limit(saved, query):
    session.save_session([{"role": "user", "content": "翻上次的结果"}], "qwen-legacy", "older-snapshot")
    for i in range(22):
        session.save_session([], "latest-model", f"recent-{i:02}")
    assert [row["id"] for row in session.list_sessions(query)] == ["older-snapshot"]


def test_by_folder_only_that_folder(saved, tmp_path):
    archive(saved, "this-project", str(tmp_path.resolve()))
    archive(saved, "child-project", str(tmp_path / "child"))
    archive(saved, "invalid-field", [str(tmp_path)])
    session.save_session([], "legacy-model", "old-format")
    assert [row["id"] for row in session.list_sessions("", cwd=tmp_path)] == ["this-project"]
    assert len(session.list_sessions("")) == 4


def test_hidden_content_is_not_searched_unless_asked(saved):
    session.save_session([{"role": "user", "content": "A" * 80 + "hidden-value"},
                          {"role": "assistant", "content": "hidden-value"}], "model", "saved")
    assert session.list_sessions("hidden-value") == []
    session.save_session([{"role": "user", "content": "Opening prompt"},
                          {"role": "assistant", "content": "Straße details"}], "model", "matching")
    assert [row["id"] for row in session.list_sessions("STRASSE", search_content=True)] == ["matching"]


# -- forking ------------------------------------------------------------------------


def test_a_fork_keeps_the_turns_before_and_leaves_the_original(saved):
    prefix = [
        {"role": "user", "content": "private starting point"},
        {"role": "assistant", "content": None, "tool_calls": [
            {"id": f"call_{i}", "type": "function", "function": {"name": "read_file", "arguments": "{}"}} for i in (1, 2)]},
        {"role": "tool", "tool_call_id": "call_1", "content": "first note"},
        {"role": "tool", "tool_call_id": "call_2", "content": "second note"},
        {"role": "assistant", "content": "private answer"},
    ]
    sid = session.save_session([*prefix, {"role": "user", "content": "try the first approach"}], "saved-model", "original")
    before = (saved / f"{sid}.json").read_bytes()
    child = session.fork_session(session.read_session(sid), 2)
    assert child != sid and session.load_session(child) == (prefix, "saved-model")
    assert (saved / f"{sid}.json").read_bytes() == before
    with pytest.raises(ValueError, match="out of range"):
        session.fork_session(session.read_session(sid), 3)


@pytest.mark.parametrize("collapse", [False, True])
def test_a_summary_is_no_turn_of_its_own(saved, collapse):
    history = [m for turn in ("old", "keep", "drop") for m in
               ({"role": "user", "content": f"{turn} notes"}, {"role": "assistant", "content": f"{turn} answer"})]
    marker, ack = (ContextManager._COLLAPSE_MARKER, ContextManager._COLLAPSE_ACK) if collapse else \
        (ContextManager._SUMMARY_MARKER, ContextManager._SUMMARY_ACK)
    history[:2] = [{"role": "user", "content": f"{marker}\nold things"}, {"role": "assistant", "content": ack}]
    sid = session.save_session(history, "saved-model", "original")
    assert len(session.read_session(sid).retained_turn_starts()) == 2
    child = session.fork_session(session.read_session(sid), 2)
    assert session.load_session(child) == (history[:4], "saved-model")


def test_a_fork_belongs_to_the_folder_of_the_original(saved, tmp_path):
    origin = tmp_path / "original-project"
    origin.mkdir()
    archive(saved, "source", str(origin.resolve()))
    child = session.fork_session(session.read_session("source"), 1)
    stored = json.loads((saved / f"{child}.json").read_text(encoding="utf-8"))
    assert stored["cwd"] == str(origin.resolve()) and stored["messages"] == []


# -- exporting ----------------------------------------------------------------------


def test_the_export_has_only_what_was_said(saved):
    marker, ack = ContextManager._SUMMARY_MARKER, ContextManager._SUMMARY_ACK
    history = [
        {"role": "user", "content": f"{marker}\nprivate summary"}, {"role": "assistant", "content": ack},
        {"role": "system", "content": "private system message"},
        {"role": "user", "content": "你好\n\n`next step`"},
        {"role": "assistant", "content": "Visible answer.", "tool_calls": [{"function": {"arguments": "private"}}],
         "reasoning_content": "private reasoning"},
        {"role": "tool", "content": "private tool response"},
    ]
    saved.mkdir()
    (saved / "fixture.json").write_text(json.dumps({"model": "m", "messages": history}, ensure_ascii=False), encoding="utf-8")
    assert session.read_session("fixture").to_markdown() == \
        "# Session fixture\n\n## User\n\n你好\n\n`next step`\n\n## Assistant\n\nVisible answer.\n"
    session.save_session([{"role": "tool", "content": "hidden"}], "m", "empty")
    assert session.read_session("empty").to_markdown() == "# Session empty\n\nNo retained dialogue.\n"


def test_all_are_exported_with_an_index_and_nothing_is_overwritten(saved, tmp_path):
    archive(saved, "alpha", str(tmp_path), "Visible prompt")
    session.save_session([{"role": "tool", "content": "private tool output"}], "empty-model", "beta")
    (saved / "corrupt.json").write_text('{"model": "m", "messages": null}', encoding="utf-8")
    before = {p.name: p.read_bytes() for p in saved.iterdir()}
    destination = tmp_path / "backup"
    assert len(session.export_all_sessions(destination)) == 2
    assert (destination / "alpha.md").read_text(encoding="utf-8") == "# Session alpha\n\n## User\n\nVisible prompt\n"
    assert [row["id"] for row in json.loads((destination / "index.json").read_text(encoding="utf-8"))] == ["beta", "alpha"]
    assert {p.name: p.read_bytes() for p in saved.iterdir()} == before
    with pytest.raises((OSError, ValueError), match="exists"):
        session.export_all_sessions(destination)
