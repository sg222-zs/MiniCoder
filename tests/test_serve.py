"""The engine process (改造 I, minicoder.start since U14): the protocol, approvals and interrupts."""

import http.server
import json
import os
import queue
import random
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from minicoder import Agent
from minicoder.demo import ScriptedLLM
from minicoder.llm import LLMResponse, ToolCall
from minicoder.permissions import Permission
from minicoder.sandbox import HostRunner, InterruptibleRunner
from minicoder.serve import Server, change_preview
from minicoder.tools.agent import AgentTool
from minicoder.tools.bash import BashTool
from minicoder.tools.edit import EditFileTool

from .test_events import _Tool, calls, check_stream

posix_signals = pytest.mark.skipif(os.name == "nt", reason="Windows cannot send these signals to one process")


class Client:
    """The other end of the pipes. `events` collects everything received."""

    def __init__(self, stdin_fd, stdout_fd):
        self.stdin_fd, self.stdout_fd = stdin_fd, stdout_fd
        self.events, self._buffer, self._seen = [], b"", 0
        # a thread, since Windows cannot wait for a pipe with a timeout
        self._chunks = queue.SimpleQueue()
        threading.Thread(target=self._pump, daemon=True).start()

    def _pump(self):
        data = b"?"
        while data:
            try:
                data = os.read(self.stdout_fd, 65536)
            except OSError:
                data = b""
            self._chunks.put(data)

    def send(self, type, **fields):
        os.write(self.stdin_fd, json.dumps({"type": type, **fields}).encode() + b"\n")

    def say(self, text="go"):
        self.send("user_message", text=text)

    def _read(self, timeout):
        try:
            data = self._chunks.get(timeout=timeout)
        except queue.Empty:
            raise AssertionError(f"no event within {timeout}s; so far: {self.events}") from None
        if not data:
            self._chunks.put(data)  # the end stays the end, for whoever reads again
        *lines, self._buffer = (self._buffer + data).split(b"\n")
        self.events += [json.loads(line) for line in lines]  # every line must be valid JSON
        return bool(data)

    def wait(self, type, timeout=10):
        """The next event of this type that no earlier wait() returned or skipped."""
        while True:
            while self._seen < len(self.events):
                self._seen += 1
                if self.events[self._seen - 1]["type"] == type:
                    return self.events[self._seen - 1]
            assert self._read(timeout), f"stream ended before {type}: {self.events}"

    def drain(self):
        while self._read(10):
            pass


def serve(script, client_code, tools=(), llm=None, runner=None, allow_all=False, permission=None, exit_code=0, **kwargs):
    """Run a server on this (main) thread and client_code(client) on another."""
    (in_r, in_w), (out_r, out_w) = os.pipe(), os.pipe()
    client = Client(in_w, out_r)
    server = Server(os.fdopen(in_r, "rb"), os.fdopen(out_w, "wb"))
    permission = permission or Permission(allow_all=allow_all)
    permission.ask = server.ask
    agent = Agent(
        llm=llm or ScriptedLLM(script), tools=list(tools), on_event=server.events, permission=permission, **kwargs,
    )
    failure = []

    def drive():
        try:
            client_code(client)
            os.close(in_w)
        except BaseException as e:  # noqa: BLE001
            failure.append(e)
            server.shutdown()
        client.drain()

    thread = threading.Thread(target=drive)
    thread.start()
    code = server.run(agent, runner)
    server._writer.close()
    thread.join(10)
    os.close(out_r)
    if failure:
        raise failure[0]
    check_stream(client.events)
    assert code == exit_code
    _check_history(agent.messages)
    return agent, client.events


def _check_history(messages):
    """Every tool call has exactly one reply, or the next request is rejected."""
    asked = [c["id"] for m in messages for c in m.get("tool_calls") or []]
    answered = [m["tool_call_id"] for m in messages if m["role"] == "tool"]
    assert sorted(asked) == sorted(answered)


def statuses(events, type="turn_finished"):
    return [e["status"] for e in events if e["type"] == type]


def edit_call(path, old, new):
    return LLMResponse(tool_calls=[ToolCall(id="e1", name="edit_file", arguments={
        "file_path": str(path), "old_string": old, "new_string": new})])


def bash_calls(*commands):
    return LLMResponse(tool_calls=[
        ToolCall(id=f"b{i}", name="bash", arguments={"command": c}) for i, c in enumerate(commands)])


# -- the protocol ------------------------------------------------------------------


def test_messages_run_in_order_and_end_of_stdin_lets_them_finish():
    def client(c):
        c.say("one")
        c.wait("turn_finished")
        c.say("two")  # the end of stdin follows at once: the turn still runs

    _, events = serve([LLMResponse(content="1"), LLMResponse(content="2")], client)
    assert events[0]["type"] == "ready"
    assert [e["text"] for e in events if e["type"] in ("turn_started", "text_delta")] == ["one", "1", "two", "2"]


def test_eight_parallel_tools_never_mix_their_lines():
    big = [_Tool("read_file", lambda tag: f"{tag}\n中文" * 9_000)]  # far larger than a pipe buffer
    _, events = serve([calls(*["read_file"] * 8), LLMResponse(content="ok")], lambda c: c.say(), big)
    results = {e["call_id"]: e["result"] for e in events if e["type"] == "tool_finished"}
    assert results == {f"c{i}": f"{i}\n中文" * 9_000 for i in range(8)}


def test_bad_commands_are_reported_and_survived():
    bad = [b"{nope", b"[1]", b'{"type": "dance"}', b'{"type": "user_message", "text": " "}',
           b'{"type": "set_plan_mode"}', b'{"type": "approval_response", "decision": "maybe"}',
           b'{"type": "approval_response", "request_id": "approval_9", "decision": "once"}',
           b'{"type": "approval_response", "request_id": [], "decision": "once"}', b"\xff\xfe", b'{"type": []}']

    def client(c):
        os.write(c.stdin_fd, b"\n".join(bad) + b"\n\n")
        c.say()

    _, events = serve([LLMResponse(content="alive")], client)
    # a message that cannot be a message is refused with an id, so that the client knows which
    assert len([e for e in events if e["type"] in ("error", "message_refused")]) == len(bad)
    assert statuses(events) == ["done"]


def test_plan_mode_applies_to_the_next_call():
    def client(c):
        c.send("set_plan_mode", enabled=True)
        c.say()

    agent, events = serve([calls("bash"), LLMResponse(content="plan")], client, [_Tool("bash")])
    assert agent.plan_mode
    assert statuses(events, "tool_finished") == ["denied"]
    assert not [e for e in events if e["type"] == "approval_requested"]


def test_a_failed_turn_does_not_end_the_session():
    def client(c):
        c.say("one")
        c.wait("turn_finished")
        c.send("undo")
        c.wait("undo_finished")

    _, events = serve([], client)
    assert statuses(events) == ["error"]


@posix_signals
def test_compact_on_request_and_stopped_halfway():
    asked = threading.Event()

    class Slow(ScriptedLLM):
        def chat(self, messages, **kwargs):
            if "getting too long" in str(messages[-1]["content"]) and not asked.is_set():
                asked.set()
                time.sleep(20)
            return super().chat(messages=messages, **kwargs)

    def client(c):
        c.send("compact")
        assert c.wait("compact_finished")["status"] == "nothing"
        c.say("word " * 2000)
        c.wait("turn_finished")
        c.send("compact")
        assert asked.wait(10)
        c.send("interrupt")
        stopped = c.wait("compact_finished")
        assert stopped["status"] == "interrupted" and stopped["before"] == stopped["after"]
        c.send("compact")
        done = c.wait("compact_finished")
        assert done["status"] == "done" and done["summary"]
        c.send("compact")  # nothing new was said
        assert c.wait("compact_finished")["status"] == "nothing"
        c.say("word " * 2000)
        c.wait("turn_finished")
        c.send("compact")  # there is no reply left in the script
        failed = c.wait("compact_finished")
        assert failed["status"] == "failed" and failed["error"] and failed["before"] == failed["after"]

    agent, events = serve([], client, llm=Slow([LLMResponse(content="long " * 2000), LLMResponse(content="## Goal"), LLMResponse(content="x")]))
    assert agent.context.has_summary_prefix(agent.messages)
    kinds = [e["type"] for e in events]
    assert kinds.count("compact_started") == kinds.count("compact_finished") == 5


# -- approvals ---------------------------------------------------------------------


def test_approve_an_edit_from_its_diff_then_undo_it(tmp_path):
    path = tmp_path / "a.txt"
    path.write_text("one\ntwo")

    def client(c):
        c.say()
        request = c.wait("approval_requested")
        assert path.read_text() == "one\ntwo"  # nothing happens before the answer
        assert request["preview"].endswith(
            " one\n-two\n\\ No newline at end of file\n+2\n\\ No newline at end of file\n")
        c.send("approval_response", request_id=request["request_id"], decision="once")
        c.wait("turn_finished")
        assert path.read_text() == "one\n2"
        c.send("undo")
        assert c.wait("undo_finished")["remaining"] == 0

    _, events = serve([edit_call(path, "two", "2"), LLMResponse(content="ok")], client, [EditFileTool()])
    assert path.read_text() == "one\ntwo"
    assert statuses(events, "tool_finished") == ["ok"]


@pytest.mark.parametrize(("decision", "requests", "outcome"), [
    ("deny", 2, ["denied", "denied"]), ("once", 2, ["ok", "ok"]), ("always", 1, ["ok", "ok"]),
])
def test_decisions(decision, requests, outcome):
    def client(c):
        c.say()
        for _ in range(requests):
            c.send("approval_response", request_id=c.wait("approval_requested")["request_id"], decision=decision)
        c.wait("turn_finished")

    script = [calls("bash"), calls("bash"), LLMResponse(content="ok")]
    _, events = serve(script, client, [_Tool("bash")])
    assert statuses(events, "tool_finished") == outcome
    assert [e["decision"] for e in events if e["type"] == "approval_resolved"] == [decision] * requests


def test_nobody_left_to_approve_means_deny():
    def client(c):
        c.say()
        c.wait("approval_requested")  # then the client closes stdin without answering

    _, events = serve([calls("bash"), LLMResponse(content="ok")], client, [_Tool("bash")])
    assert statuses(events, "tool_finished") == ["denied"]
    assert statuses(events) == ["done"]


def test_preview_is_empty_when_there_is_nothing_to_show(tmp_path):
    binary = tmp_path / "b"
    binary.write_bytes(b"\xff\x00")
    assert change_preview("bash", {"command": "ls"}) == ""
    assert change_preview("write_file", {"file_path": str(binary), "content": "x"}) == ""
    assert change_preview("write_file", {}) == ""
    assert change_preview("edit_file", {"file_path": str(tmp_path / "no"), "old_string": "a", "new_string": "b"}) == ""


def test_preview_shows_all_of_a_long_change(tmp_path):
    text = "".join(f"line {i}\n" for i in range(5000))
    preview = change_preview("write_file", {"file_path": str(tmp_path / "new"), "content": text})
    assert preview.count("\n+line ") == 5000


# -- interrupts --------------------------------------------------------------------


@pytest.mark.parametrize("batch", [("bash",), ("bash", "read_file", "bash")])
def test_interrupt_an_approval_then_carry_on(batch):
    def client(c):
        c.say("one")
        c.wait("approval_requested")
        c.send("interrupt")
        c.wait("turn_finished")
        c.say("two")

    agent, events = serve([calls(*batch), LLMResponse(content="fine")], client, [_Tool("bash"), _Tool()])
    assert statuses(events) == ["interrupted", "done"]
    assert [e["decision"] for e in events if e["type"] == "approval_resolved"] == ["interrupted"]
    assert agent.messages[-1]["content"] == "fine"


@pytest.mark.parametrize("count", [1, 3])
def test_interrupt_kills_the_running_command_and_its_children(count, tmp_path):
    runner = InterruptibleRunner(HostRunner())
    commands = [f"touch {tmp_path}/s{i}; (sleep 2; touch {tmp_path}/late{i}) & wait" for i in range(count)]
    began = []

    def client(c):
        c.say("one")
        while len(list(tmp_path.glob("s*"))) < 1:
            time.sleep(0.01)
        began.append(time.monotonic())
        c.send("interrupt")
        c.wait("turn_finished")
        began.append(time.monotonic())
        c.say("two")  # bash works again in the next turn

    script = [bash_calls(*commands), bash_calls("echo back"), LLMResponse(content="ok")]
    _, events = serve(script, client, [BashTool(runner)], runner=runner, allow_all=True)
    assert began[1] - began[0] < 1.5
    assert statuses(events) == ["interrupted", "done"]
    assert statuses(events, "tool_finished") == ["interrupted"] * count + ["ok"]
    assert len(list(tmp_path.glob("s*"))) == 1  # they run one after another, and the others never started
    time.sleep(max(0, 2.3 - (time.monotonic() - began[0])))
    assert not list(tmp_path.glob("late*"))


class _SlowLLM(ScriptedLLM):
    """Streams for a long time when the script says SLOW."""

    def chat(self, messages, tools=None, on_token=None, on_reasoning=None, max_tokens=None):
        if self._turns and self._turns[0] == "SLOW":
            self._turns.pop(0)
            for _ in range(500):
                time.sleep(0.02)
                if on_token:
                    on_token("z")
        return super().chat(messages, tools, on_token, on_reasoning)


def test_interrupt_a_streaming_reply():
    def client(c):
        c.say("one")
        c.wait("text_delta")
        c.send("interrupt")
        c.wait("turn_finished", timeout=2)
        c.say("two")

    _, events = serve(None, client, llm=_SlowLLM(["SLOW", LLMResponse(content="ok")]))
    assert statuses(events) == ["interrupted", "done"]


def _team(*tasks):
    return LLMResponse(tool_calls=[ToolCall(id="t", name="agent", arguments={"tasks": [{"task": t} for t in tasks]})])


class _TeamLLM(_SlowLLM):
    """The main agent plays the script; each sub-agent asks for bash, or streams."""

    def chat(self, messages, tools=None, on_token=None, on_reasoning=None, max_tokens=None):
        text = messages[1]["content"]
        if "worker-bash" in text:
            return calls("bash")
        if "worker-slow" in text:
            return _SlowLLM(["SLOW", LLMResponse(content="never")]).chat(messages, tools, on_token)
        return super().chat(messages, tools, on_token, on_reasoning)


def test_interrupt_reaches_sub_agents_on_worker_threads():
    """One worker waits for approval, one for its turn to ask, one streams."""
    def client(c):
        c.say("one")
        c.send("approval_response", request_id=c.wait("approval_requested")["request_id"], decision="once")
        c.wait("approval_requested")
        c.send("interrupt")
        c.wait("turn_finished", timeout=2)
        c.say("two")

    llm = _TeamLLM([_team("worker-bash", "worker-bash", "worker-slow"), LLMResponse(content="ok")])
    _, events = serve(None, client, [AgentTool(), _Tool("bash")], llm=llm)
    assert statuses(events, "tool_finished")[-1] == "interrupted"
    assert statuses(events)[-1] == "done"


def test_interrupt_without_a_turn_does_nothing():
    def client(c):
        c.send("interrupt")
        c.say("one")
        c.wait("turn_finished")
        c.send("interrupt")
        c.say("two")

    _, events = serve([LLMResponse(content="1"), LLMResponse(content="2")], client)
    assert len(statuses(events)) == 2


def test_interrupt_right_after_the_message_is_not_lost():
    def client(c):
        os.write(c.stdin_fd, b'{"type": "user_message", "text": "go"}\n{"type": "interrupt"}\n')

    _, events = serve(None, client, llm=_SlowLLM(["SLOW"]))
    assert statuses(events) == ["interrupted"]


def test_interrupts_at_random_moments_keep_every_promise():
    """serve() checks the stream and the history; here only the timing varies."""
    turns = 120
    script = []
    for _ in range(turns):
        script += [calls("read_file"), calls("read_file", "grep", "read_file"), LLMResponse(content="ok")]
    rng = random.Random(7)

    def client(c):
        for _ in range(turns):
            c.say()
            time.sleep(rng.random() * 0.008)
            c.send("interrupt")
            c.send("interrupt")
            c.wait("turn_finished")

    tools = [_Tool("read_file", lambda tag: time.sleep(0.001) or tag), _Tool("grep")]

    class Endless(ScriptedLLM):
        def chat(self, *args, **kwargs):
            self._turns = self._turns or list(script)
            return super().chat(*args, **kwargs)

    _, events = serve(script, client, tools, llm=Endless(script))
    assert len(statuses(events)) == turns
    assert set(statuses(events)) == {"interrupted", "done"}  # the timing covers both


def test_shutdown_stops_the_turn_and_drops_the_queue():
    def client(c):
        c.say("one")
        c.say("two")
        c.wait("text_delta")
        c.send("shutdown")

    _, events = serve(None, client, llm=_SlowLLM(["SLOW", LLMResponse(content="never")]))
    assert statuses(events) == ["interrupted"]


def test_a_client_that_disappears_ends_the_server():
    (in_r, in_w), (out_r, out_w) = os.pipe(), os.pipe()
    server = Server(os.fdopen(in_r, "rb"), os.fdopen(out_w, "wb"))
    agent = Agent(llm=_SlowLLM(["SLOW"]), tools=[], on_event=server.events)
    os.write(in_w, b'{"type": "user_message", "text": "go"}\n')  # stdin stays open
    os.close(out_r)
    began = time.monotonic()
    server.run(agent)
    assert time.monotonic() - began < 3
    os.close(in_w)


# -- the real process ----------------------------------------------------------------


class _FakeAPI(http.server.BaseHTTPRequestHandler):
    """Just enough of an OpenAI-compatible endpoint: replays server.replies."""

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        getattr(self.server, "requests", []).append(request)
        reply = self.server.replies.pop(0)
        if isinstance(reply, str):
            delta = {"content": reply}
        else:
            delta = {"tool_calls": [
                {"index": i, "id": f"c{i}", "function": {"name": n, "arguments": json.dumps(a)}}
                for i, (n, a) in enumerate(reply)]}
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for chunk in ({"choices": [{"index": 0, "delta": delta}]},
                      {"choices": [], "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}}):
            body = {"id": "x", "object": "chat.completion.chunk", "created": 0, "model": "m", **chunk}
            self.wfile.write(f"data: {json.dumps(body)}\n\n".encode())
        self.wfile.write(b"data: [DONE]\n\n")

    def log_message(self, *args):
        pass


@pytest.fixture
def process(tmp_path):
    """start(replies, *argv, **env) -> (Popen, Client) of a real engine process."""
    api = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _FakeAPI)
    threading.Thread(target=api.serve_forever, daemon=True).start()
    started = []

    def start(replies, *argv, **env):
        api.replies = list(replies)
        clean = {k: v for k, v in os.environ.items() if not k.startswith(("MINICODER_", "OPENAI_"))} | {"MINICODER_BROWSER_WINDOW": "0"}
        proc = subprocess.Popen(
            [sys.executable, "-c", "from minicoder.start import main; main()", *argv], cwd=tmp_path,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env={**clean, "HOME": str(tmp_path / "home"), "USERPROFILE": str(tmp_path / "home"), "PYTHONPATH": str(Path(__file__).parent.parent),
                 "OPENAI_API_KEY": "test", "OPENAI_BASE_URL": f"http://127.0.0.1:{api.server_port}/v1", **env},
        )
        started.append(proc)
        return proc, Client(proc.stdin.fileno(), proc.stdout.fileno())

    yield start
    for proc in started:
        proc.kill()
        proc.wait()
        for pipe in (proc.stdin, proc.stdout, proc.stderr):
            pipe.close()
    api.shutdown()
    api.server_close()


def test_process_keeps_stdin_and_stdout_for_the_protocol(process):
    # `cat` without a file reads stdin: it must see the end of it, not our next message
    proc, client = process([[("bash", {"command": "cat; echo to-stdout; echo to-stderr >&2"})], "ok"], MINICODER_MODE="full")
    client.say()
    client.wait("turn_finished")
    result = next(e for e in client.events if e["type"] == "tool_finished")
    assert result["result"] == "to-stdout\nto-stderr"  # one after the other, as in a terminal: the page shows it as it comes
    assert client.events[-1]["usage"]["prompt_tokens"] == 20
    client.send("shutdown")  # stdin stays open, the process must still exit cleanly
    client.drain()
    assert proc.wait(10) == 0
    assert proc.stderr.read() == b""


def test_engine_does_not_pass_model_keys_to_commands(process):
    command = 'if [ -n "$MINICODER_API_KEY$OPENAI_API_KEY$DEEPSEEK_API_KEY" ]; then echo inherited; else echo clean; fi'
    proc, client = process([[("bash", {"command": command})], "ok"], MINICODER_MODE="full", MINICODER_SANDBOX="off",
                           MINICODER_API_KEY="fake-one", DEEPSEEK_API_KEY="fake-two")
    client.say()
    assert client.wait("tool_finished")["result"] == "clean"
    assert client.wait("turn_finished")["status"] == "done"
    client.send("shutdown")
    assert proc.wait(10) == 0


def test_process_saves_every_turn_and_resumes(process, tmp_path):
    proc, client = process(["first", "second"], MINICODER_AUTOSAVE="1")
    session_id = client.wait("ready")["session_id"]
    path = tmp_path / "home" / ".minicoder" / "sessions" / f"{session_id}.json"
    client.say("one")
    client.wait("turn_finished")
    client.say("two")
    proc.stdin.close()
    client.drain()
    assert proc.wait(10) == 0
    saved = [m["content"] for m in json.loads(path.read_text())["messages"]]
    assert [m for m in saved if not m.startswith("<harness-note")] == ["one", "first", "two", "second"]
    assert len(list(path.parent.iterdir())) == 1

    proc, client = process(["third"], "--resume", session_id, MINICODER_AUTOSAVE="1")
    ready = client.wait("ready")
    assert (ready["session_id"], ready["messages"]) == (session_id, 5)  # with the note whether memory is on
    client.say("three")
    proc.stdin.close()
    client.drain()
    assert len(json.loads(path.read_text())["messages"]) == 7  # that note is not said again


@posix_signals
@pytest.mark.parametrize(("signum", "code"), [(signal.SIGTERM, 143), (signal.SIGINT, 130)])
def test_process_signals(process, signum, code):
    proc, client = process([])
    client.wait("ready")
    proc.send_signal(signum)
    assert proc.wait(10) == code


@posix_signals
@pytest.mark.parametrize(("signum", "code", "waits_for"), [
    (signal.SIGTERM, 143, "ready"), (signal.SIGINT, 130, "ready"), (signal.SIGTERM, 143, "approval_requested")])
def test_a_signal_that_does_not_wake_the_main_thread(signum, code, waits_for, tmp_path):
    """Python runs handlers on the main thread, between two of its steps. A signal
    that comes just before that thread begins to wait does not end the wait, which
    happened to 1 in 50 engines stopped right after their start. A signal to
    another thread has the same effect, but every time."""
    path = tmp_path / "a.txt"
    path.write_text("old")

    def client_code(client):
        if waits_for == "approval_requested":
            client.say()
        client.wait(waits_for)
        time.sleep(0.3)  # until the main thread waits
        signal.pthread_kill(threading.get_ident(), signum)
        client.drain()  # the server ends by itself, while stdin is still open

    _, events = serve([edit_call(path, "old", "new")], client_code, [EditFileTool()], exit_code=code)
    assert statuses(events) == (["interrupted"] if waits_for == "approval_requested" else [])
    assert path.read_text() == "old"


@posix_signals
def test_process_sigint_stops_only_the_running_turn(process):
    proc, client = process([[("bash", {"command": "sleep 30"})], "fine"], MINICODER_MODE="full")
    client.say("one")
    client.wait("tool_started")
    time.sleep(0.3)
    proc.send_signal(signal.SIGINT)
    assert client.wait("turn_finished", timeout=5)["status"] == "interrupted"
    client.say("two")
    assert client.wait("turn_finished")["status"] == "done"


@pytest.mark.parametrize("mode", ["before_headers", "mid_stream"])
def test_interrupt_aborts_hung_http_llm_request_promptly(mode):
    """Works on Windows too: interrupting a blocked socket unblocks in < 1.5s and the next turn succeeds."""
    from minicoder.llm import LLM

    entered = threading.Event()
    release = threading.Event()
    call_count = 0

    class _HangingAPI(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            nonlocal call_count
            self.rfile.read(int(self.headers.get("Content-Length", "0")))
            call_count += 1
            if call_count == 1:
                if mode == "mid_stream":
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.end_headers()
                    chunk = {"id": "x", "object": "chat.completion.chunk", "created": 0, "model": "m",
                             "choices": [{"index": 0, "delta": {"content": "part"}}]}
                    self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
                    self.wfile.flush()
                entered.set()
                release.wait(10)
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            body = {"id": "x", "object": "chat.completion.chunk", "created": 0, "model": "m",
                    "choices": [{"index": 0, "delta": {"content": "recovered"}}]}
            self.wfile.write(f"data: {json.dumps(body)}\n\n".encode())
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()

        def log_message(self, *args):
            pass

    api = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _HangingAPI)
    threading.Thread(target=api.serve_forever, daemon=True).start()
    elapsed = []
    try:
        llm = LLM(model="m", api_key="test", base_url=f"http://127.0.0.1:{api.server_port}/v1")

        def client(c):
            c.say("one")
            if mode == "mid_stream":
                c.wait("text_delta", timeout=5)
            assert entered.wait(5)
            time.sleep(0.05)
            t0 = time.monotonic()
            c.send("interrupt")
            fin = c.wait("turn_finished", timeout=3)
            elapsed.append(time.monotonic() - t0)
            assert fin["status"] == "interrupted"
            c.say("two")
            fin2 = c.wait("turn_finished", timeout=5)
            assert fin2["status"] == "done"

        agent, events = serve(None, client, llm=llm)
        assert elapsed and elapsed[0] < 1.5
        assert statuses(events) == ["interrupted", "done"]
        assert agent.messages[-1]["content"] == "recovered"
    finally:
        release.set()
        api.shutdown()
        api.server_close()
