"""Background bash commands (改造 F): background.py and the run_in_background parameter."""

import contextlib
import os
import shlex
import sys
import time

import pytest

from minicoder import Agent, Config, cli
from minicoder.background import NOTICE_PREFIX, BackgroundError, BackgroundManager, read_log
from minicoder.demo import ScriptedLLM
from minicoder.goal import GoalController
from minicoder.llm import LLMResponse, ToolCall
from minicoder.memory import dialogue_text
from minicoder.permissions import Permission
from minicoder.sandbox import HostRunner
from minicoder.tools import ALL_TOOLS, BashTool
from minicoder.tools.agent import AgentTool
from minicoder.tools.background_bash import BackgroundBashTool
from minicoder.tools.bash import get_tracked_cwd, set_tracked_cwd

from .conftest import repl_with

posix_only = pytest.mark.skipif(os.name == "nt", reason="checks POSIX processes")


@pytest.fixture
def manager():
    m = BackgroundManager(HostRunner())
    yield m
    m.close()


def _wait_for(condition, seconds=10):
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, "timed out waiting"
        time.sleep(0.02)


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    # a killed orphan stays visible until init reaps it
    try:
        with open(f"/proc/{pid}/stat") as f:
            return f.read().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return sys.platform != "linux"


def _bash(command, call_id="b1", **kwargs):
    return LLMResponse(tool_calls=[ToolCall(
        id=call_id, name="bash", arguments={"command": command, "run_in_background": True, **kwargs})])


class _RecordingLLM(ScriptedLLM):
    """ScriptedLLM that keeps what each call was sent."""

    def __init__(self, script):
        super().__init__(script)
        self.seen = []

    def chat(self, messages, tools=None, **kwargs):
        self.seen.append([dict(m) for m in messages])
        return super().chat(messages, tools, **kwargs)


# --- the manager -----------------------------------------------------------------

def test_start_returns_at_once_and_the_result_is_collected_once(manager, tmp_path):
    began = time.monotonic()
    task = manager.start("sleep 2; echo finished", str(tmp_path))
    assert time.monotonic() - began < 1.5
    assert [t.id for t in manager.running()] == ["bg_1"] and manager.collect() == []

    manager.wait_all()
    [notice] = manager.collect()
    assert notice.startswith(f"{NOTICE_PREFIX}bg_1: completed, exit code 0, ")
    assert "Command: sleep 2; echo finished" in notice
    assert notice.endswith("Output:\nfinished")
    assert str(task.log) in notice
    assert manager.collect() == [] and manager.tasks() == []


def test_failure_reports_exit_code_and_stderr(manager, tmp_path):
    manager.start("echo broken >&2; exit 3", str(tmp_path))
    manager.wait_all()
    [notice] = manager.collect()
    assert "failed, exit code 3" in notice and "broken" in notice


def test_runs_in_the_given_directory_without_a_terminal_stdin(manager, tmp_path):
    (tmp_path / "marker.txt").write_text("x")
    manager.start("ls; cat; echo after-cat", str(tmp_path))  # cat would hang on an inherited stdin
    manager.wait_all()
    [notice] = manager.collect()
    assert "marker.txt" in notice and "after-cat" in notice


@posix_only
@pytest.mark.parametrize("ending", ["timeout", "stop", "cancel", "close"])
def test_every_ending_kills_the_whole_process_group(manager, tmp_path, ending):
    pids = tmp_path / "pids"
    manager.start(f"sleep 60 & echo $! > {shlex.quote(str(pids))}; sleep 60", str(tmp_path),
                  timeout=1 if ending == "timeout" else 60)
    _wait_for(lambda: pids.exists() and pids.read_text().strip())
    child = int(pids.read_text())

    if ending == "timeout":
        manager.wait_all()
        assert "timed out" in manager.collect()[0]
    elif ending == "stop":
        assert manager.stop("bg_1") is True
        manager.wait_all()
        assert "stopped by the user" in manager.collect()[0]
        assert manager.stop("bg_1") is False
    elif ending == "cancel":
        manager.cancel_all()
        assert manager.tasks() == [] and manager.collect() == []
    else:
        log_dir = manager._log_dir
        manager.close()
        assert not log_dir.exists()
    _wait_for(lambda: not _alive(child))


def test_number_of_running_tasks_is_limited(tmp_path):
    manager = BackgroundManager(HostRunner(), max_running=1)
    try:
        manager.start("sleep 30", str(tmp_path))
        with pytest.raises(BackgroundError, match="already running"):
            manager.start("echo hi", str(tmp_path))
    finally:
        manager.close()


def test_long_logs_keep_head_and_tail(tmp_path):
    log = tmp_path / "x.log"
    log.write_text("HEAD" + "x" * 50_000 + "TAIL")
    text = read_log(log)
    assert text.startswith("HEAD") and text.endswith("TAIL")
    assert "50008 bytes total" in text and len(text) < 4200
    assert read_log(tmp_path / "missing").startswith("(log unreadable")


# --- the tool ----------------------------------------------------------------------

def test_default_bash_tool_is_unchanged():
    assert "run_in_background" not in BashTool.parameters["properties"]
    assert all(type(t) is BashTool for t in ALL_TOOLS if t.name == "bash")


def test_foreground_calls_behave_as_before(manager):
    tool = BackgroundBashTool(manager=manager)
    assert tool.execute(command="echo hi") == "hi"
    assert manager.tasks() == []


def test_background_call_returns_the_id_and_log(manager, tmp_path):
    tool = BackgroundBashTool(manager=manager)
    previous = get_tracked_cwd()
    set_tracked_cwd(str(tmp_path))
    try:
        out = tool.execute(command="cd / && echo hi", run_in_background=True)
        assert get_tracked_cwd() == str(tmp_path)  # its cd does not move the session
    finally:
        set_tracked_cwd(previous)
    [task] = manager.tasks()
    assert out.startswith("Started background task bg_1 (timeout 600s)") and str(task.log) in out


def test_background_calls_pass_the_same_blacklist(manager):
    out = BackgroundBashTool(manager=manager).execute(command="rm -rf /", run_in_background=True)
    assert "Blocked" in out and manager.tasks() == []


def test_start_failure_comes_back_as_text(manager, tmp_path):
    previous = get_tracked_cwd()
    set_tracked_cwd(str(tmp_path / "gone"))
    try:
        out = BackgroundBashTool(manager=manager).execute(command="echo hi", run_in_background=True)
    finally:
        set_tracked_cwd(previous)
    assert out.startswith("Error: background task not started") and manager.tasks() == []


def test_background_bash_still_needs_consent(manager):
    agent = Agent(llm=ScriptedLLM([_bash("echo hi"), LLMResponse(content="ok")]),
                  tools=[BackgroundBashTool(manager=manager)], permission=Permission())
    agent.chat("go")
    assert agent.messages[2]["content"].startswith("Permission denied") and manager.tasks() == []


def test_subagents_get_the_plain_bash_tool_on_the_same_runner(manager):
    tool = BackgroundBashTool(runner=manager.runner, manager=manager)
    parent = Agent(llm=ScriptedLLM([]), tools=[tool, AgentTool()])
    child = parent._tool_by_name["agent"]._new_subagent()
    assert type(child._tool_by_name["bash"]) is BashTool
    assert child._tool_by_name["bash"].runner is tool.runner
    assert child.background is None


# --- the loop ----------------------------------------------------------------------

def test_result_reaches_the_model_between_two_rounds(manager, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    class _Wait(BashTool):
        name = "other_work"

        def execute(self, command: str) -> str:
            (tmp_path / "go").touch()  # not before: the result must not arrive a round early
            manager.wait_all()
            return "did something else"

    llm = _RecordingLLM([
        _bash("while [ ! -e go ]; do sleep 0.05; done; echo from-background"),
        LLMResponse(tool_calls=[ToolCall(id="o1", name="other_work", arguments={"command": "x"})]),
        LLMResponse(content="all done"),
    ])
    agent = Agent(llm=llm, tools=[BackgroundBashTool(manager=manager), _Wait()])
    assert agent.chat("go") == "all done"
    last = llm.seen[2][-1]
    assert last["role"] == "user" and last["content"].startswith(NOTICE_PREFIX)
    assert "from-background" in last["content"]
    assert agent.messages[-2] == last  # part of the history, not a one-off injection


def test_repl_style_turn_ends_without_waiting_and_delivers_next_turn(manager):
    llm = _RecordingLLM([_bash("sleep 2; echo late"), LLMResponse(content="started"), LLMResponse(content="it passed")])
    agent = Agent(llm=llm, tools=[BackgroundBashTool(manager=manager)])
    assert agent.chat("run it") == "started"
    assert manager.running()
    manager.wait_all()
    assert agent.chat("and?") == "it passed"
    assert [m["content"][:17] for m in llm.seen[2][-2:]] == ["and?", NOTICE_PREFIX]


def test_one_shot_waits_for_the_result_before_the_final_answer(manager):
    manager.wait_at_end = True
    llm = _RecordingLLM([_bash("sleep 0.3; echo 5 passed"), LLMResponse(content="started"), LLMResponse(content="5 passed")])
    agent = Agent(llm=llm, tools=[BackgroundBashTool(manager=manager)])
    assert agent.chat("run the tests") == "5 passed"
    assert "Output:\n5 passed" in llm.seen[2][-1]["content"]


def test_goal_is_judged_only_after_background_tasks_end(manager):
    judge = _RecordingLLM([LLMResponse(content='{"ok": true, "reason": "5 passed"}')])
    llm = ScriptedLLM([_bash("sleep 0.3; echo 5 passed"), LLMResponse(content="started"), LLMResponse(content="done")])
    agent = Agent(llm=llm, tools=[BackgroundBashTool(manager=manager)],
                  goal=GoalController("tests pass", judge_llm=judge))
    assert agent.chat("go") == "done"
    assert agent.goal.status == "met" and agent.goal.checks == 1
    assert "bg_1: completed" in judge.seen[0][1]["content"]  # the evidence was there


def test_plan_mode_does_not_wait(manager, tmp_path):
    manager.wait_at_end = True
    manager.start("sleep 30", str(tmp_path))
    agent = Agent(llm=ScriptedLLM([LLMResponse(content="plan")]), tools=[BackgroundBashTool(manager=manager)])
    agent.plan_mode = True
    assert agent.chat("plan it") == "plan"


def test_reset_drops_the_tasks(manager, tmp_path):
    agent = Agent(llm=ScriptedLLM([]), tools=[BackgroundBashTool(manager=manager)])
    manager.start("sleep 30", str(tmp_path))
    agent.reset()
    assert manager.tasks() == []


def test_notices_are_not_taken_for_the_users_words(manager):
    notice = {"role": "user", "content": f"{NOTICE_PREFIX}bg_1: completed, exit code 0, 1.0s]\npassword output"}
    assert dialogue_text([{"role": "user", "content": "hello"}, notice]) == "USER: hello"

    class _Memory:
        extract_enabled = False

        def recall(self, query, llm, context=""):
            self.asked = (query, context)

        def prompt(self):
            return ""

    memory = _Memory()
    agent = Agent(llm=ScriptedLLM([LLMResponse(content="ok")]), tools=[], memory=memory)
    agent.messages = [{"role": "user", "content": "first"}, notice]
    agent.chat("second")
    assert memory.asked == ("second", "first")


# --- config, CLI, REPL ----------------------------------------------------------------

def _run_main(monkeypatch, tmp_path, *argv):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MINICODER_API_KEY", "test-key")
    monkeypatch.setattr(sys, "argv", ["minicoder", *argv])
    monkeypatch.setattr(cli, "load_mcp_tools", list)
    monkeypatch.setattr(cli.signal, "signal", lambda *a: None)
    captured = {}
    monkeypatch.setattr(cli, "_run_once", lambda agent, prompt: captured.setdefault("agent", agent))
    monkeypatch.setattr(cli, "_repl", lambda agent, config: captured.setdefault("agent", agent))
    cli.main()
    return captured["agent"]


def test_cli_is_off_by_default(monkeypatch, tmp_path):
    assert Config.from_env().background is False
    agent = _run_main(monkeypatch, tmp_path, "-p", "hi")
    assert type(agent._tool_by_name["bash"]) is BashTool and agent.background is None


def test_cli_waits_at_the_end_only_in_one_shot_mode(monkeypatch, tmp_path):
    monkeypatch.setenv("MINICODER_BACKGROUND", "1")
    closed = []
    monkeypatch.setattr(cli.atexit, "register", closed.append)
    one_shot = _run_main(monkeypatch, tmp_path, "-p", "hi")
    repl = _run_main(monkeypatch, tmp_path)
    assert [t.name for t in one_shot.tools] == [t.name for t in ALL_TOOLS]
    assert (one_shot.background.wait_at_end, repl.background.wait_at_end) == (True, False)
    assert closed == [one_shot.background.close, repl.background.close]


def test_repl_tasks_command(monkeypatch, capsys, manager):
    # the prompt is scripted, and on Windows the real one insists on a console
    monkeypatch.setattr(cli, "patch_stdout", lambda **kwargs: contextlib.nullcontext())
    agent = Agent(llm=ScriptedLLM([_bash("sleep 30"), LLMResponse(content="started")]),
                  tools=[BackgroundBashTool(manager=manager)])
    repl_with(monkeypatch, agent, ["/tasks", "go", "/tasks", "/tasks stop bg_1", "/tasks stop bg_9", "/tasks huh", "quit"])
    out = capsys.readouterr().out
    assert "No background tasks." in out
    assert "Still running: bg_1" in out
    assert "bg_1 running: sleep 30" in out
    assert "Stopped bg_1" in out and "No running task bg_9" in out and "Usage: /tasks" in out


def test_repl_tasks_command_when_off(monkeypatch, capsys):
    repl_with(monkeypatch, Agent(llm=ScriptedLLM([]), tools=[]), ["/tasks", "quit"])
    assert "Background tasks are off" in capsys.readouterr().out
