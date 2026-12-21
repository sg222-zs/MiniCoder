"""Which calls of one reply may overlap: Agent._exec_in_segments."""

import sys
import threading
import time

import pytest

from minicoder import Agent
from minicoder.demo import ScriptedLLM
from minicoder.llm import LLMResponse, ToolCall
from minicoder.permissions import Permission
from minicoder.tools.agent import AgentTool
from minicoder.tools.base import Tool
from minicoder.tools.bash import BashTool, get_tracked_cwd, set_tracked_cwd
from minicoder.tools.todo import TodoWriteTool


class _Recorder(Tool):
    """Sleeps briefly and logs when each call starts and ends."""

    description = "test tool"
    parameters = {"type": "object", "properties": {"tag": {"type": "string"}}}  # noqa: RUF012

    def __init__(self, name, log, seconds=0.05):
        self.name, self.log, self.seconds = name, log, seconds
        self.lock = threading.Lock()

    def execute(self, tag: str) -> str:
        with self.lock:
            self.log.append(("start", tag))
        time.sleep(self.seconds)
        with self.lock:
            self.log.append(("end", tag))
        return f"{tag} done"


def _calls(*pairs):
    return [ToolCall(id=str(i), name=name, arguments={"tag": tag}) for i, (name, tag) in enumerate(pairs)]


def _agent(log, **kwargs):
    tools = [_Recorder(n, log) for n in ("read_file", "grep", "edit_file", "bash")]
    return Agent(llm=ScriptedLLM([]), tools=tools, **kwargs)


def _overlap(log, a, b):
    """True if call a and call b were running at the same time."""
    at = {entry: i for i, entry in enumerate(log)}
    return at["start", a] < at["end", b] and at["start", b] < at["end", a]


def test_mutating_calls_run_alone_and_in_order():
    log = []
    batch = _calls(("read_file", "r1"), ("grep", "r2"), ("edit_file", "w1"), ("bash", "w2"), ("read_file", "r3"))
    results = _agent(log)._exec_tools(batch)

    assert results == ["r1 done", "r2 done", "w1 done", "w2 done", "r3 done"]
    assert _overlap(log, "r1", "r2")  # neighbouring reads still share the pool
    assert {tag for _, tag in log[:4]} == {"r1", "r2"}  # and finish before the edit starts
    assert log[4:] == [(event, tag) for tag in ("w1", "w2", "r3") for event in ("start", "end")]


def test_unknown_and_mcp_tools_count_as_mutating():
    log = []
    tools = [_Recorder("mcp__db__query", log)]
    agent = Agent(llm=ScriptedLLM([]), tools=tools)
    results = agent._exec_tools(_calls(("mcp__db__query", "a"), ("mcp__db__query", "b"), ("nope", "c")))
    assert not _overlap(log, "a", "b")
    assert results[2] == "Error: unknown tool 'nope'"


def test_todo_writes_land_in_call_order():
    todo = TodoWriteTool()
    original = todo.execute

    def slow_first(tasks, focus=None):
        time.sleep(0.1 if tasks[0]["content"] == "first" else 0)
        return original(tasks=tasks, focus=focus)

    todo.execute = slow_first
    agent = Agent(llm=ScriptedLLM([]), tools=[todo])
    agent._exec_tools([
        ToolCall(id=str(i), name="todo_write", arguments={"tasks": [{"content": c, "status": "pending"}]})
        for i, c in enumerate(("first", "second"))
    ])
    assert "second" in todo.render() and "first" not in todo.render()


def test_todo_write_overlaps_parallel_reads_without_splitting_them():
    log = []
    todo = TodoWriteTool()
    tools = [_Recorder("read_file", log), _Recorder("grep", log), todo]
    agent = Agent(llm=ScriptedLLM([]), tools=tools)
    results = agent._exec_tools([
        ToolCall(id="0", name="read_file", arguments={"tag": "r1"}),
        ToolCall(id="1", name="todo_write", arguments={"tasks": [{"content": "inspect code", "status": "in_progress"}]}),
        ToolCall(id="2", name="grep", arguments={"tag": "r2"}),
    ])
    assert results[0] == "r1 done"
    assert results[2] == "r2 done"
    assert "inspect code" in results[1]
    assert _overlap(log, "r1", "r2")


def test_refused_calls_are_skipped_without_splitting_the_reads():
    log = []
    batch = _calls(("read_file", "r1"), ("bash", "w1"), ("read_file", "r2"))
    results = _agent(log, permission=Permission())._exec_tools(batch)
    assert results[1].startswith("Permission denied")
    assert ("start", "w1") not in log
    assert _overlap(log, "r1", "r2")


def test_post_hooks_fire_before_the_next_segment():
    log = []

    class _Hooks:
        def run_pre(self, name, arguments):
            return None

        def run_post(self, name, arguments, result):
            log.append(("hook", arguments["tag"]))

    _agent(log, hooks=_Hooks())._exec_tools(_calls(("edit_file", "w1"), ("bash", "w2")))
    assert log == [("start", "w1"), ("end", "w1"), ("hook", "w1"), ("start", "w2"), ("end", "w2"), ("hook", "w2")]


@pytest.mark.skipif(sys.platform == "win32", reason="pwd prints git-bash paths on Windows")
def test_cd_applies_to_the_next_bash_call(tmp_path):
    (tmp_path / "sub").mkdir()
    agent = Agent(llm=ScriptedLLM([]), tools=[BashTool()])
    previous = get_tracked_cwd()
    set_tracked_cwd(str(tmp_path))
    try:
        results = agent._exec_tools([
            ToolCall(id="1", name="bash", arguments={"command": "cd sub"}),
            ToolCall(id="2", name="bash", arguments={"command": "pwd -P"}),
        ])
    finally:
        set_tracked_cwd(previous)
    assert results[1] == str((tmp_path / "sub").resolve())


def test_interrupt_keeps_the_results_of_finished_calls():
    log = []

    class _Boom(_Recorder):
        def execute(self, tag: str) -> str:
            raise KeyboardInterrupt

    batch = _calls(("edit_file", "w1"), ("bash", "boom"), ("edit_file", "w2"))
    agent = Agent(
        llm=ScriptedLLM([LLMResponse(tool_calls=batch)]),
        tools=[_Recorder("edit_file", log), _Boom("bash", log)],
    )
    with pytest.raises(KeyboardInterrupt):
        agent.chat("go")
    replies = {m["tool_call_id"]: m["content"] for m in agent.messages if m["role"] == "tool"}
    assert replies == {"0": "w1 done", "1": "[interrupted]", "2": "[interrupted]"}
    assert ("start", "w2") not in log


def test_sub_agents_that_only_look_run_side_by_side():
    log = []

    class _Agent(AgentTool):
        def execute(self, task, mode="coder"):
            return _Recorder("agent", log).execute(tag=task)

    def batch(mode):
        return [ToolCall(id=t, name="agent", arguments={"task": t, "mode": mode}) for t in ("a", "b")]

    agent = Agent(llm=ScriptedLLM([]), tools=[_Agent()])
    assert agent._exec_tools(batch("research")) == ["a done", "b done"]
    assert _overlap(log, "a", "b")
    log.clear()
    agent._exec_tools(batch("coder"))
    assert not _overlap(log, "a", "b")
