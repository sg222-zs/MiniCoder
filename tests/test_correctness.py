"""U6: what went wrong is told as it was, and nothing overwrites what the user did."""

import importlib.util
import json
import threading
import time
from pathlib import Path

from minicoder.agent import Agent
from minicoder.attachments import ToolResult
from minicoder.demo import ScriptedLLM
from minicoder.events import tool_status
from minicoder.llm import LLM, LLMResponse, ToolCall, purpose
from minicoder.tools.agent import AgentTool
from minicoder.tools.read import ReadFileTool
from minicoder.tools.todo import TodoWriteTool
from minicoder.tools.write import WriteFileTool
from tests.conftest import get_tool

EVALS = Path(__file__).parent.parent / "evals"


def team(tools=()):
    tool = AgentTool()
    Agent(llm=LLM.__new__(LLM), tools=[tool, TodoWriteTool(), *tools])
    return tool


def role(text):
    return text.split("\n", 1)[0].removeprefix("You are ").removesuffix(".")


# -- sub-agents: how they really ended -------------------------------------------------


def test_a_worker_that_ran_out_of_rounds_does_not_feed_the_next(monkeypatch):
    started = []

    def chat(self, text, **kwargs):
        started.append(role(text))
        if role(text) == "researcher":
            self.ended = "max_rounds"
            return "Found the first two of five places, then"
        return "built on it"

    monkeypatch.setattr(Agent, "chat", chat)
    result = team().execute(tasks=[{"name": "researcher", "task": "look"},
                                   {"name": "implementer", "task": "change", "depends_on": ["researcher"]}])
    assert started == ["researcher"]
    assert "Sub-agent skipped: dependency 'researcher' did not finish (max_rounds)" in result
    assert "### researcher\n[did not finish: max_rounds]" in result  # the main agent is told
    assert tool_status("agent", result) == "error"


def test_a_single_worker_that_did_not_finish_says_so(monkeypatch):
    def chat(self, text, **kwargs):
        self.ended = "circling"
        return "(stopped: the same few calls again and again)"

    monkeypatch.setattr(Agent, "chat", chat)
    result = team().execute(task="fix it")
    assert result.startswith("[Sub-agent did not finish: circling]")
    assert tool_status("agent", result) == "error"


def test_a_worker_that_finished_is_still_ok(monkeypatch):
    monkeypatch.setattr(Agent, "chat", lambda self, text, **kw: "all done")
    assert tool_status("agent", team().execute(task="fix it")) == "ok"


def test_workers_that_change_files_take_turns_and_readers_overlap(monkeypatch):
    lock, running, most = threading.Lock(), {"coder": 0, "research": 0}, {"coder": 0, "all": 0}
    readers = threading.Barrier(2)

    def chat(self, text, **kwargs):
        kind = "research" if role(text).startswith("reader") else "coder"
        with lock:
            running[kind] += 1
            most["coder"] = max(most["coder"], running["coder"])
            most["all"] = max(most["all"], sum(running.values()))
        if kind == "research":
            readers.wait(timeout=5)  # both readers at the same time, or this fails
        time.sleep(0.05)
        with lock:
            running[kind] -= 1
        return "ok"

    monkeypatch.setattr(Agent, "chat", chat)
    team().execute(tasks=[{"name": "writer1", "task": "a"}, {"name": "reader1", "task": "b", "mode": "research"},
                          {"name": "writer2", "task": "c"}, {"name": "reader2", "task": "d", "mode": "research"}])
    assert most["coder"] == 1
    assert most["all"] >= 2


# -- the status of a tool comes from the tool -------------------------------------------


def test_a_wrong_regular_expression_is_a_failure():
    assert tool_status("grep", get_tool("grep").execute(pattern="(unclosed")) == "error"


def test_a_command_is_judged_by_its_exit_code_not_its_last_line(tmp_path):
    bash = get_tool("bash")
    printed = bash.execute(command="printf 'log says\\n[exit code: 1]'")
    assert printed.endswith("[exit code: 1]") and tool_status("bash", printed) == "ok"
    failed = bash.execute(command="exit 3")
    assert tool_status("bash", failed) == "error"
    assert str(failed).endswith("[exit code: 3]")  # what the model reads is the same


def test_old_text_without_a_status_is_still_judged_by_its_words():
    assert tool_status("bash", "x\n[exit code: 1]") == "error"
    assert tool_status("read_file", "Error: a.txt not found") == "error"
    assert tool_status("read_file", "1\thello") == "ok"


def test_the_status_reaches_the_event_and_the_loop_check(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    calls = [LLMResponse(content="", tool_calls=[ToolCall(id=f"c{i}", name="grep", arguments={"pattern": "("})]) for i in range(3)]
    events = []
    agent = Agent(llm=ScriptedLLM([*calls, LLMResponse(content="gave up")]), tools=[get_tool("grep")], on_event=events.append)
    agent.chat("find it")
    assert [e["status"] for e in events if e["type"] == "tool_finished"] == ["error"] * 3
    assert any("has failed 3 times" in str(m.get("content")) for m in agent.messages)


def test_a_status_survives_shortening(tmp_path, monkeypatch):
    long = ToolResult("x" * 2_000_000 + "\n[exit code: 0]", (), status="ok")
    from minicoder.outputs import fit
    assert tool_status("bash", ToolResult(fit(long), long.attachments, long.status)) == "ok"


# -- write_file does not overwrite what changed since it was read -----------------------


def test_write_file_refuses_a_file_that_changed_after_it_was_read(tmp_path):
    path = tmp_path / "a.txt"
    path.write_text("one\n")
    ReadFileTool().execute(file_path=str(path))
    path.write_text("one\nthe user's line\n")
    result = WriteFileTool().execute(file_path=str(path), content="model's version\n")
    assert tool_status("write_file", result) == "error" and "Read it again" in result
    assert path.read_text() == "one\nthe user's line\n"
    ReadFileTool().execute(file_path=str(path))  # after reading again it may
    assert tool_status("write_file", WriteFileTool().execute(file_path=str(path), content="new\n")) == "ok"
    assert path.read_text() == "new\n"


def test_write_file_may_write_twice_and_after_its_own_edit(tmp_path):
    path = tmp_path / "a.txt"
    write = WriteFileTool()
    assert tool_status("write_file", write.execute(file_path=str(path), content="1\n")) == "ok"
    assert tool_status("write_file", write.execute(file_path=str(path), content="2\n")) == "ok"
    get_tool("edit_file").execute(file_path=str(path), old_string="2", new_string="3")
    assert tool_status("write_file", write.execute(file_path=str(path), content="4\n")) == "ok"


def test_write_file_does_not_stop_files_it_has_not_read(tmp_path):
    path = tmp_path / "a.txt"
    path.write_text("never read\n")
    assert tool_status("write_file", WriteFileTool().execute(file_path=str(path), content="new\n")) == "ok"


def test_write_file_refuses_when_the_file_changes_while_approval_waits(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    path = tmp_path / "a.txt"
    path.write_text("one\n")

    class Asks:
        reviewer, mode = None, "review"

        def check(self, name, arguments, history):
            path.write_text("the user edited this meanwhile\n")  # while the question is open, then the answer is yes

        def only_looks(self, command):
            return False

    call = ToolCall(id="w", name="write_file", arguments={"file_path": "a.txt", "content": "model\n"})
    agent = Agent(llm=ScriptedLLM([LLMResponse(content="", tool_calls=[call]), LLMResponse(content="ok")]),
                  tools=[WriteFileTool()], permission=Asks())
    agent.chat("write it")
    assert path.read_text() == "the user edited this meanwhile\n"
    assert "changed while" in next(m["content"] for m in agent.messages if m["role"] == "tool")


# -- evaluations: missing numbers are not zeros ---------------------------------------


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_task_table_averages_only_what_was_measured():
    tasks = load("tasks_run", EVALS / "tasks" / "run.py")
    results = [{"task": "a", "passed": True, "steps": 4, "input": 100, "input not cached": None, "output": 10, "seconds": 10},
               {"task": "a", "passed": False, "problem": "TimeoutError"}]
    row = tasks.table(results)["a"]
    assert row["seconds"] == 10 and row["steps"] == 4
    assert row["missing"] == 1
    assert row["input not cached"] is None  # the service did not say


def test_results_say_how_they_were_made(tmp_path, monkeypatch):
    tasks = load("tasks_run", EVALS / "tasks" / "run.py")
    monkeypatch.setenv("MINICODER_MODEL", "some-model")
    monkeypatch.setenv("MINICODER_EFFORT", "high")
    info = tasks.run_info(tasks.REPO, sorted(tasks.HERE.glob("*/request.md"))[:2])
    assert info["model"] == "some-model" and info["effort"] == "high"
    assert len(info["code"]["commit"]) == 40 and "dirty" in info["code"]
    assert len(info["tasks_hash"]) == 64
    saved = tmp_path / "r.json"
    saved.write_text(json.dumps({"info": info, "results": [{"task": "a", "passed": True, "steps": 1}]}))
    old = tmp_path / "old.json"
    old.write_text(json.dumps([{"task": "a", "passed": True, "steps": 1}]))
    assert tasks.results_of(saved) == tasks.results_of(old)  # old files still compare


# -- tokens: all of them, and no prices -------------------------------------------------


def test_usage_counts_the_reviewer_and_the_judge():
    main, reviewer, judge = (LLM.__new__(LLM) for _ in range(3))
    for llm in (main, reviewer, judge):
        LLM.__init__(llm, model="m", api_key="k")
    main._count("m", 100, 10, 40)
    with purpose("review"):
        reviewer._count("m", 30, 3, None)
    with purpose("goal check"):
        judge._count("m", 20, 2, None)
    agent = Agent(llm=main, tools=[])
    agent.side_llms = [reviewer, main]  # the reviewer may also be the main model: counted once
    agent.goal = type("Goal", (), {"judge_llm": judge})()
    usage = agent._usage()
    assert usage["prompt_tokens"] == 150 and usage["completion_tokens"] == 15
    assert usage["cached_tokens"] == 40
    assert usage["by_purpose"]["review"]["prompt"] == 30 and usage["by_purpose"]["goal check"]["prompt"] == 20
    assert "estimated_cost_usd" not in usage


def test_there_are_no_prices_left():
    import minicoder.llm as llm_module
    from minicoder import config

    assert not hasattr(llm_module, "_PRICING") and not hasattr(LLM, "estimated_cost")
    assert "max_cost_usd" not in config.Config.__dataclass_fields__


# -- a conversation saved before U6 still opens (U16a) ---------------------------------


def test_the_conversation_kept_from_before_still_opens(tmp_path, monkeypatch):
    import shutil

    from minicoder import session
    from minicoder.host.engine import events_from_messages

    kept = EVALS / "baseline" / "sample" / "old-session" / "sessions"
    monkeypatch.setattr(session, "SESSIONS_DIR", tmp_path)
    for file in kept.glob("*.json"):
        shutil.copy(file, tmp_path)
        saved = session.read_session(file.stem)
        events = events_from_messages(saved.messages)
        started = [e for e in events if e["type"] == "turn_started"]
        assert started[0]["attachments"][0]["name"] == "需求.md"
        assert [e["status"] for e in events if e["type"] == "tool_finished"] == ["ok", "ok"]
        assert any(e["type"] == "turn_finished" for e in events)
