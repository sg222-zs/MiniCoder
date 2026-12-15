"""CORECODER_AUTOSAVE (改造 I): one session file per conversation, kept current."""

import pytest

from corecoder import Agent, Config, cli, session
from corecoder.demo import ScriptedLLM
from corecoder.llm import LLMResponse

from .conftest import repl_with


@pytest.fixture
def sessions(tmp_path, monkeypatch):
    monkeypatch.setattr(session, "SESSIONS_DIR", tmp_path / "sessions")
    return lambda: {p.stem: session.read_session(p.stem) for p in (tmp_path / "sessions").glob("*.json")}


def _repl(monkeypatch, inputs, replies, autosave=True, messages=(), session_id=None):
    agent = Agent(llm=ScriptedLLM([LLMResponse(content=r) for r in replies]), tools=[])
    agent.messages = list(messages)
    agent.session_id = session_id
    repl_with(monkeypatch, agent, [*inputs, "quit"], Config(model="scripted-demo", autosave=autosave))


def test_turns_and_manual_save_share_one_file(monkeypatch, sessions):
    _repl(monkeypatch, ["one", "/save", "/pin", "two"], ["1", "2"])
    (saved,) = sessions().values()
    assert [m["content"] for m in saved.messages] == ["one", "1", "two", "2"]
    assert saved.pinned_at  # saving again keeps the pin


def test_off_by_default(monkeypatch, sessions):
    assert not Config.from_env().autosave
    _repl(monkeypatch, ["one"], ["1"], autosave=False)
    assert sessions() == {}
    _repl(monkeypatch, ["one", "/save", "/save"], ["1"], autosave=False)
    assert len(sessions()) == 2  # as before: every /save is a new session


def test_reset_starts_a_new_file(monkeypatch, sessions):
    _repl(monkeypatch, ["one", "/reset", "two"], ["1", "2"])
    assert sorted(s.messages[0]["content"] for s in sessions().values()) == ["one", "two"]


def test_a_resumed_session_continues_in_its_file(monkeypatch, sessions):
    old = [{"role": "user", "content": "old"}, {"role": "assistant", "content": "0"}]
    session_id = session.save_session(old, "scripted-demo")
    _repl(monkeypatch, ["new"], ["1"], messages=old, session_id=session_id)
    assert [len(s.messages) for s in sessions().values()] == [4]


def test_failed_turns_are_saved_too(monkeypatch, sessions):
    _repl(monkeypatch, ["one"], [])  # no reply left: the turn fails
    (saved,) = sessions().values()
    assert saved.messages == [{"role": "user", "content": "one"}]


def test_a_full_disk_does_not_end_the_conversation(monkeypatch, capsys):
    def fail(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(cli, "save_session", fail)
    _repl(monkeypatch, ["one", "two"], ["1", "2"])
    captured = capsys.readouterr()
    assert captured.err.count("Autosave failed: disk full") == 2
    assert "2" in captured.out
