"""Task recovery (U6c): a turn that broke off, because the program stopped in it or was closed.

Saved as it goes, so that the user's message and the finished tools survive a crash;
put in order when the conversation is opened again; continued only when the user says so."""

import http.server
import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from minicoder import Agent, session
from minicoder.demo import ScriptedLLM
from minicoder.events import STOPPED
from minicoder.host.engine import Engine, load_history, save_history
from minicoder.llm import LLMResponse, ToolCall
from minicoder.notes import is_note
from minicoder.tools.base import Tool
from minicoder.tools.todo import TodoWriteTool

from .test_host import Window, git, home, repo, script  # noqa: F401 -- fixtures
from .test_serve import Client, _FakeAPI

posix = pytest.mark.skipif(os.name == "nt", reason="kill -9 of one process is a POSIX test; on Windows the Job ends them all")


# -- the session file ----------------------------------------------------------------------------


@pytest.fixture
def sessions(tmp_path, monkeypatch):
    monkeypatch.setattr(session, "SESSIONS_DIR", tmp_path / "sessions")


def test_the_mark_of_a_running_turn(sessions):
    session.save_session([{"role": "user", "content": "go"}], "m", "s1", unfinished="running")
    assert session.read_session("s1").unfinished == "crashed"  # read later, it means the program stopped in it
    session.set_session_title("s1", "A title")  # others who write the file keep it
    assert session.read_session("s1").unfinished == "crashed"
    session.save_session([{"role": "user", "content": "go"}], "m", "s1", unfinished="closed")
    assert session.read_session("s1").unfinished == "closed"
    session.save_session([{"role": "user", "content": "go"}], "m", "s1")
    assert session.read_session("s1").unfinished is None
    assert session.read_session("s1").title == "A title"


# -- the agent -----------------------------------------------------------------------------------


class Look(Tool):
    """Records what was kept on disk while it ran."""

    name, description, parameters = "look", "look", {"type": "object", "properties": {}}

    def __init__(self, kept):
        self.kept = kept

    def execute(self) -> str:
        self.kept.append("running")
        return "seen"


def call(name, arguments, id="c1"):
    return LLMResponse(content="", tool_calls=[ToolCall(id=id, name=name, arguments=arguments)])


def test_kept_before_the_model_is_asked_and_before_the_tools_run():
    kept = []
    agent = Agent(llm=ScriptedLLM([call("look", {}), LLMResponse(content="done")]), tools=[Look(kept)])
    agent.on_progress = lambda: kept.append([m.get("role") for m in agent.messages if not is_note(m)])
    agent.chat("go")
    assert kept == [
        ["user"],  # the message, before anything can go wrong
        ["user", "assistant"],  # the calls, so that one can see what ran
        "running",
        ["user", "assistant", "tool"],  # their results, before the next request
    ]


def asked(*calls):
    return {"role": "assistant", "content": "", "tool_calls": [
        {"id": i, "type": "function", "function": {"name": n, "arguments": json.dumps(a)}} for i, n, a in calls]}


def test_recover_answers_the_calls_that_did_not_finish():
    agent = Agent(llm=ScriptedLLM([LLMResponse(content="checked"), LLMResponse(content="ok")]), tools=[])
    agent.messages = [{"role": "user", "content": "go"},
                      asked(("c1", "bash", {"command": "make   build"}), ("c2", "edit_file", {"file_path": "a.txt"}))]
    assert agent.recover("crashed") == ["bash: make build", "edit_file: a.txt"]
    assert [(m["tool_call_id"], m["content"]) for m in agent.messages[2:]] == [("c1", STOPPED), ("c2", STOPPED)]
    agent.chat("continue")
    resumed = next(m for m in agent.messages if is_note(m, "resumed"))
    assert agent.messages.index(resumed) == 4  # just before the message
    assert "stopped unexpectedly" in resumed["content"] and "- bash: make build" in resumed["content"]
    agent.chat("more")
    assert sum(is_note(m, "resumed") for m in agent.messages) == 1  # said once


def test_recover_keeps_the_results_that_are_there():
    agent = Agent(llm=ScriptedLLM([]), tools=[])
    agent.messages = [{"role": "user", "content": "go"}, asked(("c1", "look", {}), ("c2", "look", {})),
                      {"role": "tool", "tool_call_id": "c1", "content": "seen"}]
    assert agent.recover("closed") == ["look"]
    assert [m["content"] for m in agent.messages[2:]] == ["seen", STOPPED]
    assert "was closed" in agent.resumed


def test_nothing_to_go_on_with_after_the_last_reply():
    agent = Agent(llm=ScriptedLLM([]), tools=[])
    agent.messages = [{"role": "user", "content": "go"}, {"role": "assistant", "content": "all done"}]
    assert agent.recover("crashed") is None and agent.resumed is None


def test_going_back_forgets_what_broke_off():
    agent = Agent(llm=ScriptedLLM([]), tools=[])
    agent.messages = [{"role": "user", "content": "go"}, asked(("c1", "look", {}))]
    agent.recover("crashed")
    agent.rewind(1, "go")
    assert agent.messages == [] and agent.resumed is None


def test_the_task_list_comes_back():
    todo = TodoWriteTool()
    agent = Agent(llm=ScriptedLLM([]), tools=[todo])
    tasks = [{"content": "one", "status": "done"}, {"content": "two", "status": "in_progress"}]
    agent.messages = [{"role": "user", "content": "go"}, asked(("c1", "todo_write", {"tasks": tasks})),
                      {"role": "tool", "tool_call_id": "c1", "content": "ok"}]
    agent.restore_tasks()
    assert [t["content"] for t in todo._tasks] == ["one", "two"]


# -- a real engine, stopped hard -------------------------------------------------------------------


@pytest.fixture
def engine(tmp_path):
    """start(replies, *argv) -> (Popen, Client, requests): an engine that saves, in a git repository."""
    api = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _FakeAPI)
    api.requests = []
    threading.Thread(target=api.serve_forever, daemon=True).start()
    (tmp_path / ".gitignore").write_text("home/\n")
    (tmp_path / "a.txt").write_text("one\n")
    git(tmp_path, "init", "-q", "-b", "main")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-qm", "first")
    started = []

    def start(replies, *argv):
        api.replies = list(replies)
        clean = {k: v for k, v in os.environ.items() if not k.startswith(("MINICODER_", "OPENAI_", "DEEPSEEK_"))} | {"MINICODER_BROWSER_WINDOW": "0"}
        proc = subprocess.Popen(
            [sys.executable, "-c", "from minicoder.start import main; main()", *argv], cwd=tmp_path,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env={**clean, "HOME": str(tmp_path / "home"), "PYTHONPATH": str(Path(__file__).parent.parent),
                 "OPENAI_API_KEY": "test", "OPENAI_BASE_URL": f"http://127.0.0.1:{api.server_port}/v1",
                 "MINICODER_AUTOSAVE": "1", "MINICODER_MODE": "full", "MINICODER_SANDBOX": "off"},
        )
        started.append(proc)
        return proc, Client(proc.stdin.fileno(), proc.stdout.fileno()), api.requests

    yield start
    for proc in started:
        proc.kill()
        proc.wait()
        for pipe in (proc.stdin, proc.stdout, proc.stderr):
            pipe.close()
    api.shutdown()
    api.server_close()


def saved(tmp_path, session_id):
    return json.loads((tmp_path / "home" / ".minicoder" / "sessions" / f"{session_id}.json").read_text())


def until(found, timeout=10):
    end = time.monotonic() + timeout
    while not found():
        assert time.monotonic() < end
        time.sleep(0.05)


TASKS = [{"content": "change a.txt", "status": "in_progress"}, {"content": "check it", "status": "pending"}]
SLOW = [("bash", {"command": "echo two > a.txt; sleep 3"})]


@posix
def test_killed_in_a_command_then_continued(engine, tmp_path):
    proc, client, _ = engine([[("todo_write", {"tasks": TASKS})], SLOW])
    session_id = client.wait("ready")["session_id"]
    client.say("change it")
    client.wait("tool_started")
    client.wait("tool_started")  # the command
    until(lambda: (tmp_path / "a.txt").read_text() == "two\n")
    proc.kill()
    proc.wait()

    data = saved(tmp_path, session_id)
    assert data["running"] is True and "closed" not in data
    said = [m for m in data["messages"] if not is_note(m)]
    assert said[0]["content"] == "change it"  # the message is there
    assert said[2]["role"] == "tool"  # and the batch that finished
    assert said[-1]["tool_calls"][0]["function"]["name"] == "bash"  # and what was running

    proc, client, requests = engine(["I looked at a.txt", *[[("bash", {"command": "true"})]] * 10, "fine"], "--resume", session_id)
    ready = client.wait("ready")
    assert ready["unfinished"] == {"reason": "crashed", "calls": ["bash: echo two > a.txt; sleep 3"]}
    client.say("继续")
    client.wait("turn_finished")
    sent = requests[-1]["messages"]
    texts = [m["content"] for m in sent if m["role"] in ("user", "tool")]
    assert STOPPED in texts
    at = texts.index("继续")
    assert '<harness-note kind="resumed">' in texts[at - 1] and "first look at the files" in texts[at - 1]
    client.say("again")  # long enough for a reminder of the task list, which is there again
    client.wait("turn_finished", timeout=30)
    assert any('kind="tasks"' in str(m["content"]) and "change a.txt" in str(m["content"]) for m in requests[-1]["messages"])
    proc.stdin.close()
    client.drain()
    assert "running" not in saved(tmp_path, session_id)


@posix
def test_killed_turn_can_be_undone(engine, tmp_path):
    proc, client, _ = engine([SLOW])
    session_id = client.wait("ready")["session_id"]
    client.say("change it")
    client.wait("tool_started")
    until(lambda: (tmp_path / "a.txt").read_text() == "two\n")
    proc.kill()
    proc.wait()

    proc, client, _ = engine([], "--resume", session_id)
    client.wait("ready")
    client.send("undo_turn", preview=False)
    done = client.wait("turn_undone")
    assert done["files"] == [str((tmp_path / "a.txt").resolve())]
    assert (tmp_path / "a.txt").read_text() == "one\n"


@posix
def test_killed_while_the_model_answers(engine, tmp_path):
    proc, client, _ = engine([])  # no reply comes
    session_id = client.wait("ready")["session_id"]
    client.say("hello")
    until(lambda: (tmp_path / "home" / ".minicoder" / "sessions" / f"{session_id}.json").exists())
    proc.kill()
    proc.wait()
    proc, client, _ = engine(["hi"], "--resume", session_id)
    assert client.wait("ready")["unfinished"] == {"reason": "crashed", "calls": []}
    assert [m["content"] for m in saved(tmp_path, session_id)["messages"] if not is_note(m)] == ["hello"]


@posix
def test_killed_while_waiting_for_approval(engine, tmp_path):
    proc, client, _ = engine([SLOW])
    session_id = client.wait("ready")["session_id"]
    client.send("set_mode", mode="review")
    client.say("change it")
    client.wait("approval_requested")
    proc.kill()
    proc.wait()
    proc, client, _ = engine(["ok"], "--resume", session_id)
    assert client.wait("ready")["unfinished"]["calls"] == ["bash: echo two > a.txt; sleep 3"]
    assert (tmp_path / "a.txt").read_text() == "one\n"


@posix
def test_killed_while_compacting(engine, tmp_path):
    proc, client, _ = engine(["one", "two"])
    session_id = client.wait("ready")["session_id"]
    for text in ("first", "second"):
        client.say(text)
        client.wait("turn_finished")
    client.send("compact")  # and the model does not answer
    client.wait("compact_started")
    proc.kill()
    proc.wait()
    proc, client, _ = engine([], "--resume", session_id)
    assert client.wait("ready")["unfinished"] is None  # no turn ran
    assert [m["content"] for m in saved(tmp_path, session_id)["messages"] if not is_note(m)] == ["first", "one", "second", "two"]


def test_closed_in_a_turn_or_stopped_by_the_user(engine, tmp_path):
    proc, client, _ = engine([SLOW])
    session_id = client.wait("ready")["session_id"]
    client.say("change it")
    client.wait("tool_started")
    client.send("shutdown")
    client.drain()
    assert proc.wait(10) == 0
    assert saved(tmp_path, session_id)["closed"] is True
    proc, client, _ = engine([SLOW], "--resume", session_id)
    assert client.wait("ready")["unfinished"] == {"reason": "closed", "calls": []}  # the call was answered in order

    client.say("again")
    client.wait("tool_started")
    client.send("interrupt")  # the user stops it: that is no unfinished turn
    client.wait("turn_finished")
    proc.stdin.close()
    client.drain()
    data = saved(tmp_path, session_id)
    assert "running" not in data and "closed" not in data


# -- the Host and its record ---------------------------------------------------------------------


def test_the_record_is_written_as_the_turn_goes(home, monkeypatch):  # noqa: F811
    engine = Engine("s1", str(home))
    for event in ({"type": "turn_started", "turn_id": "turn_1", "text": "go"}, {"type": "text_delta", "text": "a"},
                  {"type": "tool_started", "call_id": "c1", "name": "bash", "arguments": {}}):
        engine._append(event)
    session.save_session([{"role": "user", "content": "go"}], "m", "s1", unfinished="running")
    assert [e["type"] for e in load_history("s1")] == ["turn_started", "text_delta", "tool_started"]  # not rebuilt from the messages
    engine._append({"type": "tool_finished", "call_id": "c1", "name": "bash", "status": "ok", "result": "", "duration_ms": 1})
    engine._append({"type": "usage"})
    engine._append({"type": "turn_finished", "turn_id": "turn_1", "status": "done"})
    assert [e["type"] for e in load_history("s1")] == ["turn_started", "text_delta", "tool_started", "tool_finished", "usage", "turn_finished"]


@posix
def test_the_host_stopped_with_its_engine(home, repo, script):  # noqa: F811
    script["go"] = [[("bash", {"command": "echo two > a.txt; sleep 3"})], "done"]
    script["继续"] = ["checked"]
    window = Window(repo)
    try:
        s = window.open()
        window.send("set_mode", session_id=s, mode="full")
        window.send("user_message", session_id=s, text="go")
        window.wait(s, "tool_started")
        until(lambda: (repo / "a.txt").read_text() == "two\n")
        engines = subprocess.run(["pgrep", "-P", str(window.proc.pid)], check=False, capture_output=True, text=True).stdout.split()
        for pid in [window.proc.pid, *map(int, engines)]:  # as the Job of U17a would
            os.kill(int(pid), signal.SIGKILL)
        window.proc.wait()
    finally:
        window.proc.kill()
        window.proc.stdout.close()

    window = Window(repo)
    try:
        window.ask("open_session", session_id=s)
        ready = window.wait(s, "ready")
        assert ready["unfinished"]["reason"] == "crashed"
        log = window.logs[s]
        assert [e["text"] for e in log if e["type"] == "turn_started"] == ["go"]  # not one more
        finished = window.find(s, "turn_finished")
        assert finished["status"] == "error" and finished["seq"] < ready["seq"]
        assert window.find(s, "tool_finished")["status"] == "interrupted"
        window.send("user_message", session_id=s, text="继续")
        assert window.wait(s, "turn_finished", 1)["status"] == "done"
        assert [e["text"] for e in window.logs[s] if e["type"] == "turn_started"] == ["go", "继续"]
    finally:
        window.proc.stdin.close()
        window.proc.wait(20)
        window.proc.stdout.close()


def test_a_crashed_record_is_closed_once(home):  # noqa: F811
    session.save_session([{"role": "user", "content": "go"}], "m", "s1", unfinished="running")
    save_history("s1", [{"type": "turn_started", "turn_id": "turn_1", "text": "go", "seq": 1}])
    import asyncio

    async def opened():
        engine = Engine("s1", str(home), command=[sys.executable, "-c", "import sys; sys.stdin.read()"])
        await engine.start()
        await engine.close()
        return engine.log

    for _ in range(2):
        log = asyncio.run(opened())
        assert [e["type"] for e in log if e["type"].startswith("turn_")] == ["turn_started", "turn_finished"]
