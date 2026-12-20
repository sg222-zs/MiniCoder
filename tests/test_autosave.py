"""Autosave (改造 I): one session file per conversation, kept current after every turn."""

import pytest

from minicoder import Agent, session, start
from minicoder.demo import ScriptedLLM
from minicoder.llm import LLMResponse


@pytest.fixture
def sessions(tmp_path, monkeypatch):
    monkeypatch.setattr(session, "SESSIONS_DIR", tmp_path / "sessions")
    return lambda: {p.stem: session.read_session(p.stem) for p in (tmp_path / "sessions").glob("*.json")}


def talk(inputs, replies, messages=()):
    """The turns, and after each one what the engine does: save."""
    agent = Agent(llm=ScriptedLLM([LLMResponse(content=r) for r in replies]), tools=[])
    agent.messages = list(messages)
    for text in inputs:
        try:
            agent.chat(text)
        except RuntimeError:  # no reply left: the turn fails
            pass
        start.autosave(agent, "session_one")
    return agent


def test_all_turns_go_into_one_file(sessions):
    talk(["one", "two"], ["1", "2"])
    (saved,) = sessions().values()
    assert [m["content"] for m in saved.messages] == ["one", "1", "two", "2"]


def test_a_resumed_session_continues_in_its_file(sessions):
    old = [{"role": "user", "content": "old"}, {"role": "assistant", "content": "0"}]
    session.save_session(old, "scripted-demo", "session_one")
    talk(["new"], ["1"], messages=old)
    assert [len(s.messages) for s in sessions().values()] == [4]


def test_failed_turns_are_saved_too(sessions):
    talk(["one"], [])
    (saved,) = sessions().values()
    assert saved.messages == [{"role": "user", "content": "one"}]


def test_nothing_said_is_not_saved(sessions):
    assert start.autosave(Agent(llm=ScriptedLLM([]), tools=[]), "session_one") is None
    assert sessions() == {}


def test_a_full_disk_does_not_end_the_conversation(monkeypatch, capsys, sessions):
    def fail(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(start, "save_session", fail)
    agent = talk(["one", "two"], ["1", "2"])
    assert capsys.readouterr().err.count("Autosave failed: disk full") == 2
    assert [m["content"] for m in agent.messages] == ["one", "1", "two", "2"]
