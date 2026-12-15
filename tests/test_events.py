"""The event stream of a turn (改造 I): events.py and Agent(on_event=...)."""

import json
import sys
import time

import pytest

from minicoder import Agent, cli
from minicoder.demo import ScriptedLLM
from minicoder.events import EventStream, RunStats, tool_status
from minicoder.llm import LLMResponse, ToolCall
from minicoder.permissions import Permission
from minicoder.tools.base import Tool


class _Tool(Tool):
    description = "test tool"
    parameters = {"type": "object", "properties": {"tag": {"type": "string"}}}  # noqa: RUF012

    def __init__(self, name="read_file", action=None):
        self.name, self.action = name, action

    def execute(self, tag: str = "x") -> str:
        return self.action(tag) if self.action else f"{tag} done"


def calls(*names):
    return LLMResponse(tool_calls=[ToolCall(id=f"c{i}", name=n, arguments={"tag": str(i)}) for i, n in enumerate(names)])


def check_stream(events):
    """The promises in the events.py docstring; every test runs its events through this."""
    assert [e["seq"] for e in events] == list(range(1, len(events) + 1))
    turn, open_calls = None, set()
    for e in events:
        if e["type"] == "turn_started":
            assert turn is None
            turn = e["turn_id"]
        elif e["type"] == "tool_started":
            assert turn and e["call_id"] not in open_calls
            open_calls.add(e["call_id"])
        elif e["type"] == "tool_finished":
            open_calls.remove(e["call_id"])  # KeyError: finished twice, or never started
        elif e["type"] == "turn_finished":
            assert e["turn_id"] == turn and not open_calls
            turn = None
    assert turn is None


def run(script, tools=(), text="go", **kwargs):
    events = []
    agent = Agent(llm=ScriptedLLM(script), tools=list(tools), on_event=events.append, **kwargs)
    try:
        agent.chat(text)
    except (KeyboardInterrupt, RuntimeError):
        pass
    check_stream(events)
    return agent, events


def kinds(events):
    return [e["type"] for e in events]


def test_order_of_a_turn_with_one_tool():
    _, events = run([calls("read_file"), LLMResponse(content="bye")], [_Tool()])
    assert kinds(events) == [
        "turn_started", "usage", "tool_started", "tool_finished", "text_delta", "usage", "turn_finished",
    ]
    assert events[0]["text"] == "go"
    assert events[2]["arguments"] == {"tag": "0"}
    assert (events[3]["status"], events[3]["result"]) == ("ok", "0 done")
    assert events[-1]["status"] == "done"
    assert events[-1]["usage"]["context_ratio"] >= 0


def test_callbacks_still_work_next_to_events():
    tokens, tools = [], []
    agent = Agent(llm=ScriptedLLM([calls("read_file"), LLMResponse(content="bye")]), tools=[_Tool()],
                  on_event=lambda e: None)
    reply = agent.chat("go", on_token=tokens.append, on_tool=lambda name, args: tools.append(name))
    assert (reply, tokens, tools) == ("bye", ["bye"], ["read_file"])


@pytest.mark.parametrize("batch", [("bash",), ("bash", "read_file")])
def test_refused_calls_finish_as_denied(batch):
    agent, events = run([calls(*batch), LLMResponse(content="ok")], [_Tool("bash"), _Tool()], permission=Permission())
    finished = {e["call_id"]: e for e in events if e["type"] == "tool_finished"}
    assert finished["c0"]["status"] == "denied"
    assert finished["c0"]["result"] == agent.messages[2]["content"]  # the client sees what the model sees
    assert len(finished) == len(batch)


def test_a_tool_that_raises_finishes_as_error():
    def boom(tag):
        raise RuntimeError("boom")

    _, events = run([calls("read_file"), LLMResponse(content="ok")], [_Tool(action=boom)])
    assert next(e for e in events if e["type"] == "tool_finished")["status"] == "error"


def test_parallel_calls_report_as_each_one_ends():
    _, events = run(
        [calls("grep", "read_file"), LLMResponse(content="ok")],
        [_Tool("grep", lambda tag: time.sleep(0.2) or "slow"), _Tool("read_file", lambda tag: "fast")],
    )
    finished = [e for e in events if e["type"] == "tool_finished"]
    assert [e["result"] for e in finished] == ["fast", "slow"]
    assert finished[1]["duration_ms"] >= 190


@pytest.mark.parametrize("batch", [("read_file",), ("read_file", "read_file", "grep")])
@pytest.mark.parametrize("safe_parallel", [False, True])
def test_interrupted_calls_are_closed(batch, safe_parallel):
    def interrupt(tag):
        raise KeyboardInterrupt

    agent, events = run([calls(*batch)], [_Tool(action=interrupt), _Tool("grep")], safe_parallel=safe_parallel)
    assert events[-1]["status"] == "interrupted"
    assert {e["status"] for e in events if e["type"] == "tool_finished"} <= {"interrupted", "ok"}
    answered = {m["tool_call_id"] for m in agent.messages if m["role"] == "tool"}
    assert answered == {f"c{i}" for i in range(len(batch))}


def test_a_reused_call_id_still_gets_its_reply():
    """Some providers number calls from zero in every reply."""
    replies = iter(["fine"])

    def once(tag):
        try:
            return next(replies)
        except StopIteration:
            raise KeyboardInterrupt from None

    agent, _ = run([calls("read_file"), calls("read_file")], [_Tool(action=once)])
    assert [m["content"] for m in agent.messages if m["role"] == "tool"] == ["fine", "[interrupted]"]


def test_interrupt_before_the_calls_enter_the_history():
    """The moment between receiving a reply and recording it: the last calls in
    the history are then those of the round before, which are all answered."""
    class History(list):
        def append(self, message):
            if message.get("tool_calls") and len(message["tool_calls"]) == 3:
                raise KeyboardInterrupt
            super().append(message)

    agent = Agent(llm=ScriptedLLM([calls("read_file"), calls("read_file", "grep", "read_file")]),
                  tools=[_Tool(), _Tool("grep")])
    agent.messages = History()
    with pytest.raises(KeyboardInterrupt):
        agent.chat("go")
    assert [m["role"] for m in agent.messages] == ["user", "assistant", "tool"]


def test_round_limit_and_errors_end_the_turn():
    _, events = run([calls("read_file"), calls("read_file")], [_Tool()], max_rounds=2)
    assert events[-1]["status"] == "max_rounds"
    _, events = run([])  # the script is empty: the LLM call raises
    assert events[-1]["status"] == "error"
    assert "ran out of turns" in events[-1]["error"]


def test_round_limit_is_forgotten_by_the_next_turn():
    events = []
    agent = Agent(llm=ScriptedLLM([calls("read_file"), LLMResponse(content="ok")]), tools=[_Tool()], max_rounds=1,
                  on_event=events.append)
    agent.chat("one")
    agent.chat("two")
    check_stream(events)
    assert [e["status"] for e in events if e["type"] == "turn_finished"] == ["max_rounds", "done"]


def test_end_turn_without_a_turn_is_silent():
    events = []
    EventStream(events.append).end_turn("interrupted")
    assert events == []


@pytest.mark.parametrize(("name", "result", "status"), [
    ("bash", "fine", "ok"),
    ("bash", "Error: printed by the program, which exited 0", "ok"),
    ("bash", "Error: timed out after 5s", "error"),
    ("bash", "Error: sandbox: gone", "error"),
    ("bash", "Error running command: no", "error"),
    ("bash", "Errors found: 0", "ok"),
    ("bash", "1 failed\n[exit code: 1]", "error"),
    ("bash", "[exit code: 1] was printed\ndone", "ok"),
    ("bash", "⚠ Blocked: format filesystem\nCommand: mkfs", "denied"),
    ("read_file", "Error: x not found", "error"),
    ("agent", "Sub-agent error: no", "error"),
    ("grep", "a.py:1: Error", "ok"),
])
def test_tool_status(name, result, status):
    assert tool_status(name, result) == status


# -- --stats-json ----------------------------------------------------------------


def _one_shot(monkeypatch, tmp_path, script, *argv):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OPENAI_API_KEY", "test")
    monkeypatch.setattr(cli, "LLM", lambda **kw: ScriptedLLM(script, model=kw["model"]))
    monkeypatch.setattr(cli, "load_mcp_tools", list)
    monkeypatch.setattr(cli, "load_hooks", lambda: None)
    path = tmp_path / "stats.json"
    monkeypatch.setattr(sys, "argv", ["minicoder", "-m", "m1", "-p", "go", "--yes", "--stats-json", str(path), *argv])
    try:
        cli.main()
    except SystemExit:
        pass
    return json.loads(path.read_text())


def test_stats_json_counts_a_run(monkeypatch, tmp_path):
    batch = LLMResponse(tool_calls=[
        ToolCall(id="a", name="bash", arguments={"command": "true"}),
        ToolCall(id="b", name="glob", arguments={"pattern": "*"}),
    ])
    stats = _one_shot(monkeypatch, tmp_path, [batch, LLMResponse(content="all done")])
    assert stats == {
        "model": "m1", "prompt_tokens": 0, "completion_tokens": 2, "estimated_cost_usd": None,
        "assistant_turns": 2, "tool_calls": {"bash": 1, "glob": 1}, "exit": "done",
    }


def test_stats_json_is_written_for_failed_runs(monkeypatch, tmp_path):
    assert _one_shot(monkeypatch, tmp_path, [])["exit"] == "error"


def test_stats_json_reports_the_goal(monkeypatch, tmp_path):
    verdict = LLMResponse(content='{"ok": false, "impossible": true, "reason": "no network"}')
    stats = _one_shot(monkeypatch, tmp_path, [LLMResponse(content="cannot"), verdict], "--goal", "site is up")
    assert stats["exit"] == "goal_impossible"


def test_stats_without_a_finished_turn_are_an_error():
    assert RunStats("m").report()["exit"] == "error"
