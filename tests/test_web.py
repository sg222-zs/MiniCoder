"""The server behind the page (改造 J): who may connect, replay, sessions."""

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

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from minicoder import checkpoints, session
from minicoder.host import engine as engine_module
from minicoder.host import projects, worktrees
from minicoder.host.changes import session_changes
from minicoder.host.engine import Engine, closing_events, coalesce, events_from_messages, load_history, save_history
from minicoder.host.sessions import Host
from minicoder.web import app as app_module
from minicoder.web.app import create_app

from .test_serve import _FakeAPI

TOKEN = "test-token"
ORIGIN = "http://127.0.0.1:8765"
WS = "ws://127.0.0.1:8765/ws"  # absolute, or the test client sends its own Host


@pytest.fixture
def home(tmp_path, monkeypatch):
    """The child process finds its home through $HOME, this process through the constants."""
    base = tmp_path / "home" / ".minicoder"
    for name in ("HOME", "USERPROFILE"):  # POSIX, Windows
        monkeypatch.setenv(name, str(tmp_path / "home"))
    monkeypatch.setattr(session, "SESSIONS_DIR", base / "sessions")
    monkeypatch.setattr(engine_module, "LOG_DIR", base / "web")
    monkeypatch.setattr(projects, "PROJECTS_FILE", base / "web" / "projects.json")
    monkeypatch.setattr(checkpoints, "CHECKPOINTS_FILE", base / "checkpoints.json")
    monkeypatch.setattr(worktrees, "COPIES", tmp_path / "home" / "copies")
    monkeypatch.setattr(worktrees, "RECORDS", base / "worktrees")
    (tmp_path / "home").mkdir()
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    return work


@pytest.fixture
def replies(monkeypatch):
    api = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _FakeAPI)
    api.replies = []
    threading.Thread(target=api.serve_forever, daemon=True).start()
    for name in list(os.environ):
        if name.startswith(("MINICODER_", "OPENAI_")):
            monkeypatch.delenv(name)
    monkeypatch.setenv("OPENAI_API_KEY", "test")
    monkeypatch.setenv("MINICODER_SANDBOX", "off")  # these tests need a command that asks first
    monkeypatch.setenv("OPENAI_BASE_URL", f"http://127.0.0.1:{api.server_port}/v1")
    monkeypatch.setenv("PYTHONPATH", str(Path(__file__).parent.parent))
    yield api.replies
    api.shutdown()
    api.server_close()


@pytest.fixture
def client(home):
    with TestClient(create_app(TOKEN, 8765), base_url=ORIGIN) as test_client:
        yield test_client


class Page:
    """What the page does with the socket, without the drawing."""

    def __init__(self, client, stream=None, after=0):
        self._context = client.websocket_connect(WS, headers={"origin": ORIGIN})
        self.stream, self.after, self.events, self._seen = stream, after, [], 0
        self.session = self.cwd = self.opened = None
        self.listing = []

    def __enter__(self):
        self.ws = self._context.__enter__()
        self.ws.send_json({"token": TOKEN})
        hello = self.ws.receive_json()
        assert hello["type"] == "connected"
        self.session = hello["last"]
        self.request("open_session", session_id=hello["last"], stream=self.stream, after=self.after)
        while self.opened is None:
            self.receive()
        self.session = self.opened
        return self

    def __exit__(self, *args):
        return self._context.__exit__(*args)

    def receive(self):
        message = self.ws.receive_json()
        if message["type"] == "reset":
            if self.session not in (None, message["session_id"]):
                self.request("unwatch", session_id=self.session)
            self.session, self.cwd = message["session_id"], message["project"]
            self.stream, self.after, self.events, self._seen = message["stream"], 0, [], 0
        elif message["type"] == "sessions":
            self.listing = message["sessions"]
        elif message["type"] == "response" and message["id"] == 1 and "error" not in message:
            self.opened = (message["result"] or {}).get("session_id", self.opened)
        elif message["type"] == "events":
            self.events += message["events"]
            self.after = self.events[-1]["seq"]
        return message

    def wait(self, type):
        while True:
            while self._seen < len(self.events):
                self._seen += 1
                if self.events[self._seen - 1]["type"] == type:
                    return self.events[self._seen - 1]
            self.receive()

    def send(self, type, **fields):
        self.ws.send_json({"type": type, "session_id": self.session, **fields})

    def request(self, method, **fields):
        self.ws.send_json({"type": "request", "id": 1, "method": method, **fields})

    def ask(self, method, **fields):
        self.ws.send_json({"type": "request", "id": 2, "method": method, **fields})
        while (message := self.receive())["type"] != "response" or message["id"] != 2:
            pass
        if "error" in message:
            raise ValueError(message["error"])
        return message["result"]

    def open(self, session_id=None, project=None):
        """Show another conversation, and return the ready event of its engine."""
        stream = self.stream
        self.request("open_session", session_id=session_id, project=project or self.cwd)
        while self.stream == stream:
            assert "error" not in self.receive()
        ready = self.wait("ready")
        self._seen = len(self.events)  # wait() is for what comes now
        return ready

    def refusal(self):
        """The next problem or failed request."""
        while (message := self.receive())["type"] != "problem" and "error" not in message:
            pass
        return message.get("error") or message["message"]

    def say(self, text):
        self.send("user_message", text=text)
        return self.wait("turn_finished")

    def texts(self):
        return [e["text"] for e in self.events if e["type"] in ("turn_started", "text_delta")]


# -- who may connect -----------------------------------------------------------------


def test_page_is_served_with_a_strict_policy(client, tmp_path, monkeypatch):
    assert client.get("/").status_code in (200, 503)  # built here, or not
    (tmp_path / "static" / "assets").mkdir(parents=True)
    (tmp_path / "static" / "index.html").write_text("<!doctype html>")
    (tmp_path / "static" / "assets" / "page.js").write_text("1")
    monkeypatch.setattr(app_module, "STATIC", tmp_path / "static")
    client = TestClient(create_app(TOKEN, 8765), base_url=ORIGIN)
    response = client.get("/")
    assert response.status_code == 200
    policy = response.headers["content-security-policy"]
    assert "default-src 'none'" in policy
    assert "unsafe" not in policy
    assert TOKEN not in response.text
    assert client.get("/assets/page.js").status_code == 200


def test_api_needs_the_token(client):
    for method, path in (("GET", "/api/uploads/x?session_id=x"), ("POST", "/api/uploads?session_id=x"), ("GET", "/api/other")):
        assert client.request(method, path).status_code == 401
        assert client.request(method, path, headers={"authorization": "Bearer wrong"}).status_code == 401
        assert client.request(method, path, headers={"authorization": f"Bearer {TOKEN}", "origin": ORIGIN}).status_code == 404


def test_a_foreign_host_name_is_refused(client):
    """DNS rebinding: evil.com resolves to 127.0.0.1, so only the name gives it away."""
    good = {"authorization": f"Bearer {TOKEN}"}
    assert client.get("/", headers={"host": "evil.com:8765"}).status_code == 403
    assert client.get("/api/uploads/x?session_id=x", headers={**good, "host": "evil.com:8765"}).status_code == 403


@pytest.mark.parametrize("headers", [
    {"origin": "http://evil.com"}, {"origin": "null"}, {}, {"origin": "http://127.0.0.1:9999"},
    {"origin": "http://evil.com:8765", "host": "evil.com:8765"}, {"origin": ORIGIN, "host": "evil.com:8765"},
])
def test_websocket_needs_our_origin(client, headers):
    with pytest.raises(WebSocketDisconnect) as refused, client.websocket_connect(WS, headers=headers):
        pass
    assert refused.value.code == 4403


@pytest.mark.parametrize("hello", [{}, {"token": "wrong"}, {"token": None}, {"token": "é"}, [], {"type": "user_message"}])
def test_websocket_needs_the_token_first(client, hello):
    with client.websocket_connect(WS, headers={"origin": ORIGIN}) as ws:
        ws.send_json(hello)
        with pytest.raises(WebSocketDisconnect) as refused:
            ws.receive_json()
    assert refused.value.code == 4401


# -- a conversation ------------------------------------------------------------------


def test_approve_an_edit_see_the_diff_undo_it(client, replies, home):
    (home / "a.txt").write_text("one\n")
    edit = [("edit_file", {"file_path": "a.txt", "old_string": "one", "new_string": "two"})]
    replies += [edit, "done"]
    with Page(client) as page:
        page.send("user_message", text="go")
        request = page.wait("approval_requested")
        assert "-one\n+two" in request["preview"]
        page.send("approval_response", request_id=request["request_id"], decision="once")
        assert page.wait("turn_finished")["status"] == "done"
        session_id = page.wait("session_saved")["session_id"]

        assert [s["id"] for s in page.ask("projects")[0]["sessions"]] == [session_id]
        (change,) = page.ask("changes", session_id=session_id)
        assert (change["path"], change["status"]) == (str(home / "a.txt"), "modified")
        with pytest.raises(ValueError, match="not open"):
            page.ask("changes", session_id="another")
        page.send("undo")
        page.wait("undo_finished")
        assert page.ask("changes", session_id=session_id) == []
    assert (home / "a.txt").read_text() == "one\n"


def test_reconnect_gets_exactly_what_it_missed(client, replies):
    replies += ["first", "second"]
    with Page(client) as page:
        page.say("one")
        seen = page.wait("session_saved")["seq"]
        stream = page.stream
        with Page(client) as other:  # a second tab, which goes on while the first is away
            other.wait("session_saved")
            page.__exit__(None, None, None)
            other.say("two")
            other.wait("session_saved")
            with Page(client, stream, seen) as back:
                back.wait("session_saved")
                assert back.stream == stream  # no reset
                assert back.texts() == ["two", "second"]
                assert back.events[0]["seq"] == seen + 1
            with Page(client) as reloaded:
                reloaded.wait("session_saved")
                reloaded.wait("session_saved")
                assert reloaded.texts() == ["one", "first", "two", "second"]


@pytest.mark.parametrize(("stream", "after"), [("old", 3), (None, 0), ("current", 10**6), ("current", "x"), ("current", -1)])
def test_an_unusable_position_means_start_over(client, replies, stream, after):
    with Page(client) as page:
        page.wait("ready")
        with Page(client, page.stream if stream == "current" else stream, after) as other:
            other.wait("ready")
            assert other.stream == page.stream
            assert other.events[0]["seq"] == 1


def test_reload_during_an_approval_can_still_answer_it(client, replies):
    replies += [[("bash", {"command": "echo hi"})], "done"]
    with Page(client) as page:
        page.send("user_message", text="go")
        page.wait("approval_requested")
    with Page(client) as page:
        request = page.wait("approval_requested")
        page.send("approval_response", request_id=request["request_id"], decision="once")
        assert page.wait("turn_finished")["status"] == "done"


def test_interrupt_plan_mode_and_model(client, replies):
    replies += [[("bash", {"command": "sleep 30"})], "next"]
    with Page(client) as page:
        page.send("user_message", text="go")
        page.wait("approval_requested")
        page.send("interrupt")
        assert page.wait("turn_finished")["status"] == "interrupted"
        page.send("set_model", model="other")
        assert page.wait("model_changed")["model"] == "other"
        page.send("set_plan_mode", enabled=True)
        assert page.wait("plan_mode_changed")["enabled"]
        assert page.say("again")["status"] == "done"


def test_switching_sessions_and_back(client, replies):
    replies += ["first", "second", "third"]
    with Page(client) as page:
        page.say("one")
        first = page.wait("session_saved")["session_id"]
        assert page.open()["session_id"] != first
        page.say("two")
        assert page.wait("session_saved")["session_id"] != first
        assert page.texts() == ["two", "second"]

        page.open(first)
        while page.texts() != ["one", "first"]:
            page.receive()
        page.say("three")
        page.wait("session_saved")
        assert page.texts() == ["one", "first", "three", "third"]
        assert [e["seq"] for e in page.events] == sorted(e["seq"] for e in page.events)
    assert [m["content"] for m in session.read_session(first).messages] == ["one", "first", "three", "third"]


@pytest.mark.parametrize("bad", ["missing", "../../etc/passwd", 5])
def test_a_session_that_cannot_be_opened_leaves_the_current_one(client, replies, bad):
    replies += ["still here"]
    with Page(client) as page:
        page.wait("ready")
        page.request("open_session", session_id=bad)
        assert page.refusal()
        page.say("go")
        assert page.texts() == ["go", "still here"]


def test_bad_commands_are_answered(client, replies):
    with Page(client) as page:
        page.wait("ready")
        page.send("shutdown")  # the page may not stop the engine behind our back
        assert page.refusal()
        page.request("shutdown")
        assert "unknown method" in page.refusal()
        page.request("open_session", nonsense=1)
        assert page.refusal()
        page.request("attach_file", session_id=page.session, path=__file__)  # only for the desktop window
        assert "unknown method" in page.refusal()
        page.send("user_message", session_id="another", text="x")
        assert "not open" in page.refusal()
        page.ws.send_text("{nope")
        assert page.refusal()


def test_a_crashed_engine_is_reported_and_can_be_restarted(home, replies):
    replies += [[("bash", {"command": "echo hi"})], "back"]
    host = Host()
    with TestClient(create_app(TOKEN, 8765, host), base_url=ORIGIN) as client, Page(client) as page:
        page.send("user_message", text="go")
        page.wait("approval_requested")
        host.sessions[page.session]._proc.kill()
        assert page.wait("approval_resolved")["decision"] == "interrupted"
        assert page.wait("tool_finished")["status"] == "interrupted"
        assert page.wait("turn_finished")["status"] == "error"
        assert page.wait("engine_stopped")["code"] != 0
        page.send("user_message", text="anyone?")
        assert page.refusal()
        crashed = page.session
        assert page.open(crashed)["session_id"] == crashed  # nothing was saved, but it keeps its place
        assert page.say("go")["status"] == "done"


@pytest.mark.parametrize("prefix", ["", os.pathsep, f".{os.pathsep}"])
def test_the_engine_does_not_import_from_the_project(home, replies, monkeypatch, prefix):
    # a sandboxed command may have left these there. They would run outside
    for name in ("openai", "json", "minicoder", "sitecustomize", "prompt_toolkit"):
        (home / f"{name}.py").write_text(f"open({str(home / 'ran')!r}, 'a').write('{name} ')")
    monkeypatch.setenv("PYTHONPATH", prefix + os.environ["PYTHONPATH"])
    proc = subprocess.run(Engine("s", str(home))._command, cwd=home, env=engine_module.engine_env(), stdin=subprocess.DEVNULL,
                          capture_output=True, timeout=60, check=False)
    assert not (home / "ran").exists(), (home / "ran").read_text()
    assert (proc.returncode, json.loads(proc.stdout.splitlines()[0])["type"]) == (0, "ready")


def test_a_missing_key_is_explained(client, replies, monkeypatch):
    monkeypatch.setenv("FORCE_COLOR", "1")
    monkeypatch.delenv("OPENAI_API_KEY")
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    with Page(client) as page:
        stopped = page.wait("engine_stopped")
        assert stopped["code"] == 1
        assert "No API key found" in stopped["stderr"]
        assert "\x1b" not in stopped["stderr"]


def test_closing_the_server_ends_the_engine_and_its_commands(home, replies):
    replies += [[("bash", {"command": f"touch {home}/began; sleep 3; touch {home}/late"})]]
    with TestClient(create_app(TOKEN, 8765), base_url=ORIGIN) as client, Page(client) as page:
        page.send("user_message", text="go")
        page.send("approval_response", request_id=page.wait("approval_requested")["request_id"], decision="once")
        while not (home / "began").exists():
            time.sleep(0.02)
        began = time.monotonic()
    assert time.monotonic() - began < 3
    assert len(list(session.SESSIONS_DIR.glob("*.json"))) == 1  # the interrupted turn is kept
    time.sleep(max(0, 3.3 - (time.monotonic() - began)))
    assert not (home / "late").exists()


# -- history ---------------------------------------------------------------------------


def _messages(*texts):
    return [{"role": "user" if i % 2 == 0 else "assistant", "content": t} for i, t in enumerate(texts)]


def _turn(text, reply):
    return [{"type": "turn_started", "turn_id": "t", "text": text}, {"type": "text_delta", "text": reply},
            {"type": "turn_finished", "turn_id": "t", "status": "done"}]


def _started(events):
    return [e["text"] for e in events if e["type"] == "turn_started"]


def test_our_record_survives_compaction(home):
    save_history("s", _turn("one", "1") + _turn("two", "2"))
    summary = session.ContextManager
    messages = [{"role": "user", "content": f"{summary._SUMMARY_MARKER}\nold things"},
                {"role": "assistant", "content": summary._SUMMARY_ACK}, *_messages("two", "2")]
    session.save_session(messages, "m", "s")
    assert _started(load_history("s")) == ["one", "two"]
    (engine_module.LOG_DIR / "s.jsonl").unlink()
    events = load_history("s")
    assert events[0]["type"] == "history_cut"
    assert _started(events) == ["two"]


def test_a_session_continued_in_the_repl_is_rebuilt(home):
    save_history("s", _turn("one", "1"))
    session.save_session(_messages("one", "1", "two", "2"), "m", "s")
    assert _started(load_history("s")) == ["one", "two"]


def test_a_damaged_record_is_not_used(home):
    session.save_session(_messages("one", "1"), "m", "s")
    save_history("s", _turn("zero", "0"))
    with (engine_module.LOG_DIR / "s.jsonl").open("a") as f:
        f.write('{"type": "turn_st')
    assert _started(load_history("s")) == ["one"]


def test_events_from_messages_close_every_call_and_turn():
    call = {"id": "c", "type": "function", "function": {"name": "bash", "arguments": '{"command": "false"}'}}
    events = events_from_messages([
        {"role": "user", "content": "go"}, {"role": "assistant", "content": None, "tool_calls": [call]},
        {"role": "tool", "tool_call_id": "c", "content": "[exit code: 1]"}, {"role": "assistant", "content": "no"},
    ])
    assert [e["type"] for e in events] == ["turn_started", "tool_started", "tool_finished", "text_delta", "turn_finished"]
    assert events[2]["status"] == "error"


def test_coalesce_keeps_the_last_seq():
    events = [{"type": t, "seq": i, "text": str(i)} for i, t in enumerate(
        ["text_delta", "text_delta", "reasoning_delta", "text_delta", "usage", "usage"], 1)]
    assert [(e["seq"], e["text"]) for e in coalesce(events)] == [(2, "12"), (3, "3"), (4, "4"), (5, "5"), (6, "6")]


def test_nothing_to_close_after_a_finished_turn():
    assert closing_events(_turn("a", "b")) == []


def test_changes_compare_with_the_state_before_the_session(home):
    checkpoints.use_session("s")
    for name, before, after in (("new", None, b"x\n"), ("same", b"a", b"a"), ("gone", b"a\n", None), ("bin", b"\xff", b"\x00\xff")):
        path = home / name
        if before is not None:
            path.write_bytes(before)
        checkpoints.record(path)
        path.write_bytes(b"in between")
        checkpoints.record(path)  # only the first record counts
        path.write_bytes(after) if after is not None else path.unlink()
    checkpoints.CHECKPOINTS_FILE = checkpoints.CHECKPOINTS_FILE.parent.parent / "checkpoints.json"  # as another process sees it
    found = {Path(c["path"]).name: c for c in session_changes("s")}
    assert {name: c["status"] for name, c in found.items()} == {"new": "added", "gone": "deleted", "bin": "modified"}
    assert found["bin"]["diff"] is None
    assert found["new"]["diff"].endswith("+x\n")


# -- the command -------------------------------------------------------------------------


def test_command_prints_its_address_and_stops_cleanly(home, replies):
    proc = subprocess.Popen([sys.executable, "-m", "minicoder.web.app", "--port", "0", "--no-open"],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                            creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
    try:
        assert "MiniCoder in" in proc.stdout.readline()
        assert proc.stdout.readline().strip().startswith("http://127.0.0.1:")
        time.sleep(0.5)
        # Ctrl+C; on Windows only Ctrl+Break can be sent to a single process group
        proc.send_signal(getattr(signal, "CTRL_BREAK_EVENT", signal.SIGINT))
        _, errors = proc.communicate(timeout=10)
        assert "Traceback" not in errors
    finally:
        proc.kill()


def test_saved_turns_are_one_json_object_per_line(home):
    save_history("s", _turn("行 一", "two\nlines"))
    lines = (engine_module.LOG_DIR / "s.jsonl").read_text(encoding="utf-8").split("\n")
    assert [json.loads(line)["type"] for line in lines if line] == ["turn_started", "text_delta", "turn_finished"]
    session.save_session(_messages("行 一", "x"), "m", "s")
    assert load_history("s")[1]["text"] == "two\nlines"
