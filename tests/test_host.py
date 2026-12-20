"""Conversations side by side, worktrees, and the pipe (改造 M)."""

import asyncio
import base64
import http.server
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

from minicoder import attachments, checkpoints, session, vision
from minicoder.host import engine as engine_module
from minicoder.host import projects, sessions, worktrees
from minicoder.host.changes import session_changes
from minicoder.host.engine import Engine
from minicoder.host.sessions import Client, Host
from minicoder.local_sandbox import LocalSandbox
from minicoder.memory import project_id
from minicoder.permissions import Permission
from minicoder.sandbox import SandboxError

from .test_serve import _FakeAPI, posix_signals

ROOT = str(Path(__file__).parent.parent)


def git(folder, *args):
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-C", str(folder), *args],
        check=True, capture_output=True, text=True,
    ).stdout.strip()


class Model(_FakeAPI):
    """Answers by what it is asked, since two conversations ask at the same time."""

    def do_POST(self):
        size = int(self.headers["Content-Length"])
        body = self.rfile.read(size)
        messages = json.loads(body)["messages"]
        at = max(i for i, m in enumerate(messages) if m["role"] == "user" and not str(m["content"]).startswith("<harness-note"))
        done = sum(m["role"] == "tool" for m in messages[at:])
        if isinstance(messages[0]["content"], list):  # whether it sees pictures, see vision.py
            steps, done = ["none"], 0
        elif messages[0]["content"].startswith("You are an independent completion checker"):
            steps, done = self.server.script["acceptance"], 0
        elif messages[0]["content"].startswith("You are the security reviewer"):
            steps, done = self.server.script.get("review", ['{"decision": "allow", "reason": "fine"}']), 0
        else:
            steps = self.server.script[messages[at]["content"].rsplit("\n", 1)[-1]]  # what was typed comes after the files
        self.server.replies = [steps[done] if done < len(steps) else "done"]
        self.rfile = io.BytesIO(body)
        super().do_POST()


@pytest.fixture
def home(tmp_path, monkeypatch):
    base = tmp_path / "home" / ".minicoder"
    base.mkdir(parents=True)
    for name in list(os.environ):
        if name.startswith(("MINICODER_", "OPENAI_")):
            monkeypatch.delenv(name)
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(tmp_path / "home"))
    monkeypatch.setenv("MINICODER_BROWSER_WINDOW", "0")  # no windows on the developer's screen
    monkeypatch.setattr(session, "SESSIONS_DIR", base / "sessions")
    monkeypatch.setattr(engine_module, "LOG_DIR", base / "web")
    monkeypatch.setattr(projects, "PROJECTS_FILE", base / "web" / "projects.json")
    monkeypatch.setattr(checkpoints, "CHECKPOINTS_FILE", base / "checkpoints.json")
    monkeypatch.setattr(attachments, "UPLOADS", base / "uploads")
    monkeypatch.setattr(worktrees, "COPIES", tmp_path / "home" / ".local" / "share" / "minicoder" / "worktrees")
    monkeypatch.setattr(worktrees, "RECORDS", base / "worktrees")
    return tmp_path


@pytest.fixture
def repo(home):
    folder = home / "cart"
    folder.mkdir()
    (folder / "a.txt").write_text("one\n")
    (folder / "sub").mkdir()
    (folder / "sub" / "b.txt").write_text("b\n")
    (folder / ".gitignore").write_text("*.log\n")
    git(folder, "init", "-q", "-b", "main")
    git(folder, "add", ".")
    git(folder, "commit", "-qm", "first")
    return folder.resolve()


@pytest.fixture
def script(monkeypatch):
    """script["what the user says"] = the replies to it, one per model call."""
    api = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Model)
    api.script = {}
    threading.Thread(target=api.serve_forever, daemon=True).start()
    monkeypatch.setenv("OPENAI_API_KEY", "test")
    monkeypatch.setenv("MINICODER_SANDBOX", "off")
    monkeypatch.setenv("OPENAI_BASE_URL", f"http://127.0.0.1:{api.server_port}/v1")
    monkeypatch.setenv("PYTHONPATH", ROOT)
    yield api.script
    api.shutdown()
    api.server_close()


class Window:
    """What a desktop window does with the pipe: one reader, conversations kept apart by ID."""

    def __init__(self, cwd):
        self.proc = subprocess.Popen([sys.executable, "-m", "minicoder.host.pipe"], cwd=cwd,
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self._changed = threading.Condition()
        self.logs, self.listing, self.answers, self.problems, self.closed = {}, [], {}, [], []
        self.messages = []  # all of them, for test_recorded.py
        self._ids = 0
        self._reader = threading.Thread(target=self._read, daemon=True)
        self._reader.start()

    def _read(self):
        for line in self.proc.stdout:
            message = json.loads(line)
            with self._changed:
                kind = message["type"]
                self.messages.append(message)
                if kind == "reset":
                    self.logs[message["session_id"]] = []
                elif kind == "events":
                    self.logs[message["session_id"]] += message["events"]
                elif kind == "sessions":
                    self.listing = message["sessions"]
                elif kind == "response":
                    self.answers[message["id"]] = message
                elif kind == "problem":
                    self.problems.append(message)
                elif kind == "closed":
                    self.closed.append(message["session_id"])
                self._changed.notify_all()

    def until(self, found, timeout=20):
        with self._changed:
            assert self._changed.wait_for(found, timeout), (self.logs, self.listing, self.answers, self.problems)
            return found()

    def send(self, type, **fields):
        self.proc.stdin.write(json.dumps({"type": type, **fields}).encode() + b"\n")
        self.proc.stdin.flush()

    def ask(self, method, **fields):
        self._ids += 1
        me = self._ids
        self.send("request", id=me, method=method, **fields)
        answer = self.until(lambda: self.answers.get(me))
        if "error" in answer:
            raise ValueError(answer["error"])
        return answer["result"]

    def open(self, **fields):
        session_id = self.ask("open_session", **fields)["session_id"]
        self.until(lambda: self.find(session_id, "ready"))
        return session_id

    def find(self, session_id, kind, nth=0):
        found = [e for e in self.logs.get(session_id, []) if e["type"] == kind]
        return found[nth] if len(found) > nth else None

    def wait(self, session_id, kind, nth=0):
        return self.until(lambda: self.find(session_id, kind, nth))

    def status(self, session_id):
        return next((s["status"] for s in self.listing if s["session_id"] == session_id), None)

    def allow(self, session_id, nth=0, decision="once"):
        request = self.wait(session_id, "approval_requested", nth)
        self.send("approval_response", session_id=session_id, request_id=request["request_id"], decision=decision)


@pytest.fixture
def window(home, repo, script):
    made = Window(repo)
    yield made
    made.proc.stdin.close()
    try:
        assert made.proc.wait(20) == 0
    finally:
        made.proc.kill()
        made._reader.join(5)
        made.proc.stdout.close()


def edit(new, old="one"):
    return [("edit_file", {"file_path": "a.txt", "old_string": old, "new_string": new})]


# -- side by side, through the pipe ----------------------------------------------------


def test_two_conversations_change_the_same_file_in_their_own_copies(window, script, repo):
    script |= {"two": [edit("two")], "three": [edit("three")]}
    a, b = window.open(worktree=True), window.open(worktree=True)
    for session_id, text in ((a, "two"), (b, "three")):
        window.send("user_message", session_id=session_id, text=text)
    for session_id in (a, b):  # both wait at the same time
        window.wait(session_id, "approval_requested")
    window.until(lambda: window.status(a) == window.status(b) == "waiting")
    for session_id in (b, a):
        window.allow(session_id)
        window.wait(session_id, "turn_finished")
    diffs = [window.ask("changes", session_id=s) for s in (a, b)]
    assert [len(d) for d in diffs] == [1, 1]
    assert "-one\n+two" in diffs[0][0]["diff"] and "-one\n+three" in diffs[1][0]["diff"]
    assert (repo / "a.txt").read_text() == "one\n"

    window.send("undo", session_id=a)
    window.wait(a, "undo_finished")
    assert window.ask("changes", session_id=a) == []
    assert len(window.ask("changes", session_id=b)) == 1
    window.ask("close_session", session_id=a)
    window.until(lambda: window.closed == [a])
    script["again"] = [edit("four", "three")]
    window.send("user_message", session_id=b, text="again")  # the other one goes on
    window.allow(b, 1)
    assert window.wait(b, "turn_finished", 1)["status"] == "done"
    assert "+four" in window.ask("changes", session_id=b)[0]["diff"]


def test_an_interrupt_stops_one_of_two(window, script):
    script |= {"slow": [[("bash", {"command": "sleep 30"})]], "x": [[("bash", {"command": "sleep 1; echo hi"})]]}
    a, b = window.open(), window.open()
    window.send("user_message", session_id=a, text="slow")
    window.send("user_message", session_id=b, text="x")
    window.allow(a)
    window.allow(b)
    window.until(lambda: window.status(a) == window.status(b) == "running")
    window.send("interrupt", session_id=a)
    assert window.wait(a, "turn_finished")["status"] == "interrupted"
    assert window.wait(b, "turn_finished")["status"] == "done"


def test_undo_a_turn_through_the_host(window, script, repo):
    script["go"] = [edit("two"), [("bash", {"command": "echo x > b.txt; rm c.txt"})], "done"]
    (repo / "c.txt").write_text("mine, in no commit")
    session_id = window.open()
    window.send("set_mode", session_id=session_id, mode="full")
    window.send("user_message", session_id=session_id, text="go")
    assert window.wait(session_id, "turn_finished")["undo"] == {"commands": True, "problem": None}
    window.send("undo_turn", session_id=session_id, preview=True)
    plan = window.wait(session_id, "turn_undo_planned")
    assert [os.path.basename(p) for p in plan["files"]] == ["a.txt", "b.txt", "c.txt"] and (repo / "b.txt").exists()
    window.send("undo_turn", session_id=session_id)
    assert window.wait(session_id, "turn_undone")["files"] == plan["files"]
    assert (repo / "a.txt").read_text() == "one\n" and (repo / "c.txt").read_text().startswith("mine") and not (repo / "b.txt").exists()


def test_one_file_is_taken_back_and_the_model_is_told(window, script, repo):
    """U6f: the others stay, a new one goes, and undo of the turn leaves the one alone."""
    script["go"] = [edit("two"), [("edit_file", {"file_path": "sub/b.txt", "old_string": "b", "new_string": "bee"})],
                    [("write_file", {"file_path": "new.txt", "content": "fresh\n"})], "done"]
    session_id = window.open()
    assert window.find(session_id, "ready")["skills"]["default"] is True
    window.send("set_mode", session_id=session_id, mode="full")
    window.send("user_message", session_id=session_id, text="go")
    window.wait(session_id, "turn_finished")
    assert len(window.ask("changes", session_id=session_id)) == 3

    assert window.ask("revert_file", session_id=session_id, path=str(repo / "a.txt")) == {"deleted": False}
    window.wait(session_id, "file_reverted")
    assert (repo / "a.txt").read_text() == "one\n" and (repo / "sub" / "b.txt").read_text() == "bee\n"
    assert window.ask("revert_file", session_id=session_id, path=str(repo / "new.txt")) == {"deleted": True}
    assert not (repo / "new.txt").exists()
    assert [c["path"] for c in window.ask("changes", session_id=session_id)] == [str(repo / "sub" / "b.txt")]
    with pytest.raises(ValueError, match="not among the changes"):
        window.ask("revert_file", session_id=session_id, path=str(repo / ".gitignore"))
    window.wait(session_id, "file_reverted", 1)
    window.until(lambda: sum("put this file back" in str(m["content"]) for m in session.read_session(session_id).messages) == 2)

    (repo / "a.txt").write_text("mine\n")  # the user goes on with it
    window.send("undo_turn", session_id=session_id)
    window.wait(session_id, "turn_undone")
    assert (repo / "sub" / "b.txt").read_text() == "b\n" and (repo / "a.txt").read_text() == "mine\n"


def test_the_chosen_mode_stays_when_the_engine_starts_again(window):
    """Turning a skill off starts idle conversations again; the mode the user chose goes along."""
    session_id = window.open()
    window.send("set_mode", session_id=session_id, mode="full")
    window.send("set_mode", session_id=session_id, mode="plan")
    window.wait(session_id, "plan_mode_changed")
    resets = lambda: sum(m["type"] == "reset" and m["session_id"] == session_id for m in window.messages)
    before = resets()
    window.ask("set_skill", name="commit", enabled=False)
    window.until(lambda: resets() > before)  # a new process, and so a new log
    assert window.wait(session_id, "ready")["mode"] == "review"
    assert window.wait(session_id, "mode_changed")["mode"] == "full"
    assert window.wait(session_id, "plan_mode_changed")["enabled"] is True


def test_one_file_is_taken_back_in_a_worktree(window, script, repo):
    script["go"] = [edit("two"), [("bash", {"command": "echo x > made.txt"})], "done"]
    session_id = window.open(worktree=True)
    window.send("set_mode", session_id=session_id, mode="full")
    window.send("user_message", session_id=session_id, text="go")
    window.wait(session_id, "turn_finished")
    folder = Path(worktrees.find(session_id)["path"])
    assert len(window.ask("changes", session_id=session_id)) == 2
    window.ask("revert_file", session_id=session_id, path=str(folder / "a.txt"))
    assert (folder / "a.txt").read_text() == "one\n" and (folder / "made.txt").exists()
    assert window.ask("revert_file", session_id=session_id, path=str(folder / "made.txt")) == {"deleted": True}
    assert window.ask("changes", session_id=session_id) == [] and (repo / "a.txt").read_text() == "one\n"


def test_what_the_project_wants_to_start_is_agreed_to_once(window, repo):
    (repo / ".minicoder").mkdir()
    file = repo / ".minicoder" / "launch.json"
    file.write_text(json.dumps({"configurations": [{"name": "web", "command": "exit 3"}]}))
    session_id = window.open()
    assert window.ask("server_options", session_id=session_id)[0]["new"] is True
    with pytest.raises(ValueError, match="agree"):
        window.ask("server_start", session_id=session_id, name="web")
    with pytest.raises(ValueError, match="exit code 3"):
        window.ask("server_start", session_id=session_id, name="web", agreed=True)
    assert window.ask("server_options", session_id=session_id)[0]["new"] is False
    file.write_text(file.read_text().replace("exit 3", "exit 4"))
    assert window.ask("server_options", session_id=session_id)[0]["new"] is True


def test_commands_in_the_background_are_listed_and_can_be_stopped(window, script, monkeypatch):
    window.ask("save_settings", values={"background": True})
    script["go"] = [[("bash", {"command": "echo started; sleep 60", "run_in_background": True})], "it runs"]
    session_id = window.open()
    window.send("set_mode", session_id=session_id, mode="full")
    window.send("user_message", session_id=session_id, text="go")
    (task,) = window.wait(session_id, "tasks_changed")["tasks"]
    assert (task["id"], task["status"]) == ("bg_1", "running")
    window.wait(session_id, "session_saved")
    window.until(lambda: "started" in window.ask("task_log", session_id=session_id, task_id="bg_1"))
    assert window.ask("task_log", session_id=session_id, task_id="../../etc/passwd") == ""
    window.send("stop_task", session_id=session_id, id="bg_1")
    assert window.wait(session_id, "tasks_changed", 1)["tasks"][0]["status"] == "stopped by the user"


def test_a_command_in_the_foreground_shows_its_output_and_can_go_to_the_background(window, script):
    # background commands are off, as by default: the model is not offered them, the user still can
    script["go"] = [[("bash", {"command": "echo started; sleep 60; echo never"})], "went on"]
    session_id = window.open()
    window.send("set_mode", session_id=session_id, mode="full")
    window.send("user_message", session_id=session_id, text="go")
    (task,) = window.wait(session_id, "tasks_changed")["tasks"]
    assert (task["status"], task["foreground"]) == ("running", True)
    window.until(lambda: "started" in window.ask("task_log", session_id=session_id, task_id=task["id"]))  # as it writes
    window.send("to_background", session_id=session_id, id=task["id"])
    finished = window.wait(session_id, "tool_finished")
    assert f"moved this command to the background as task {task['id']}" in finished["result"]
    window.wait(session_id, "turn_finished")  # the turn did not wait for the sleep
    window.send("stop_task", session_id=session_id, id=task["id"])
    assert window.wait(session_id, "tasks_changed", 2)["tasks"][0]["status"] == "stopped by the user"


def test_what_a_sub_agent_does_reaches_the_window(window, script):
    script["go"] = [[("agent", {"tasks": [{"name": "scout", "task": "find the parser"}]})], "it reported"]
    script["find the parser"] = [[("bash", {"command": "echo found"})], "in src"]  # what the worker is told ends with its task
    session_id = window.open()
    window.send("set_mode", session_id=session_id, mode="full")
    window.send("user_message", session_id=session_id, text="go")
    window.wait(session_id, "turn_finished")
    sub = [e for e in window.logs[session_id] if e["type"].startswith("subagent_")]
    assert [e["type"] for e in sub] == ["subagent_started", "subagent_tool_started", "subagent_tool_finished", "subagent_text", "subagent_finished"]
    assert sub[2]["result"] == "found" and (sub[4]["status"], sub[4]["report"]) == ("done", "in src")
    # its command ran through the task list too, and its output can still be read
    window.until(lambda: "found" in window.ask("task_log", session_id=session_id, task_id="bg_1"))


def test_the_list_of_skills(window, repo):
    (repo / ".minicoder" / "skills" / "deploy").mkdir(parents=True)
    (repo / ".minicoder" / "skills" / "deploy" / "SKILL.md").write_text("---\nname: deploy\ndescription: Ships it.\n---\nx")
    found = {s["name"]: s["source"] for s in window.ask("skills", project=str(repo))}
    assert found["deploy"] == "project" and found["commit"] == "builtin"


def test_undo_in_a_shared_folder_spares_the_other_conversation(window, script, repo):
    script |= {"two": [edit("two")], "three": [edit("three", "two")]}
    a, b = window.open(), window.open()
    for session_id, text in ((a, "two"), (b, "three")):
        window.send("user_message", session_id=session_id, text=text)
        window.allow(session_id)
        window.wait(session_id, "turn_finished")
    (mine,), (theirs,) = (window.ask("changes", session_id=s) for s in (a, b))
    assert (mine["changed_since"], theirs["changed_since"]) == (True, False)
    assert "-two\n+three" in theirs["diff"]
    window.send("undo", session_id=a)
    assert "changed after the edit" in window.wait(a, "undo_finished")["message"]
    assert (repo / "a.txt").read_text() == "three\n"


def test_always_holds_in_a_conversation_that_is_already_open(window, script, repo):
    script |= {"one": [edit("two")], "more": [edit("three", "two")]}
    a, b = window.open(), window.open()
    window.send("user_message", session_id=a, text="one")
    window.allow(a, decision="always")
    window.wait(a, "turn_finished")
    window.send("user_message", session_id=b, text="more")
    assert window.wait(b, "turn_finished")["status"] == "done"
    assert window.find(b, "approval_requested") is None
    assert (repo / "a.txt").read_text() == "three\n"


def test_a_crash_concerns_one_conversation(window, script):
    script |= {"hi": [], "still there?": []}
    a, b = window.open(), window.open()
    window.send("user_message", session_id=a, text="hi")
    window.wait(a, "session_saved")
    children = subprocess.run(["pgrep", "-P", str(window.proc.pid), "-f", a], capture_output=True, text=True, check=False).stdout.split() \
        if os.name != "nt" else []
    if not children:
        pytest.skip("needs pgrep")
    os.kill(int(children[0]), signal.SIGKILL)
    window.wait(a, "engine_stopped")
    window.until(lambda: window.status(a) == "stopped")
    window.send("user_message", session_id=a, text="hi")
    window.until(lambda: window.problems)
    window.send("user_message", session_id=b, text="still there?")
    assert window.wait(b, "turn_finished")["status"] == "done"
    window.ask("open_session", session_id=a)  # starts it again, with what was said
    window.until(lambda: window.status(a) == "idle" and window.logs[a] and window.logs[a][0]["type"] == "turn_started")


def test_files_come_through_the_pipe(window, home):
    session_id = window.open()
    picture = vision.number_png("4827")
    shot = home / "截图.png"
    shot.write_bytes(picture)
    by_path = window.ask("attach_file", session_id=session_id, path=str(shot))
    pasted = window.ask("upload", session_id=session_id, name="x.png", data=base64.b64encode(picture).decode())
    assert (by_path["name"], by_path["id"]) == ("截图.png", pasted["id"])
    shown = window.ask("picture", session_id=session_id, file=pasted["id"])
    assert (shown["type"], base64.b64decode(shown["data"])) == ("image/png", picture)
    for method, fields in (("attach_file", {"path": str(home)}), ("attach_file", {"path": str(home / "missing")}),
                           ("upload", {"name": "a.txt", "data": "%%%"}), ("picture", {"file": "../../x.png"})):
        with pytest.raises(ValueError, match="."):
            window.ask(method, session_id=session_id, **fields)


def test_nonsense_is_answered(window):
    window.proc.stdin.write(b"{nope\n[]\n\n")
    window.send("shutdown")
    window.send("user_message", session_id="x", text="hi")
    window.until(lambda: len(window.problems) == 4)
    for method, fields in (("nope", {}), ([], {}), ("open_session", {"session_id": 5}), ("open_session", {"session_id": "gone"}),
                           ("open_session", {"project": "relative"}), ("changes", {}), ("remove_worktree", {"session_id": []})):
        with pytest.raises(ValueError, match="."):
            window.ask(method, **fields)
    assert window.ask("projects") is not None


@posix_signals
@pytest.mark.parametrize("how", ["killed", "terminated", "stdin"])
def test_nothing_stays_behind(home, repo, script, how):
    script |= {"a": [[("bash", {"command": f"echo $$ > {home}/a.pid; sleep 60"})]], "b": []}
    window = Window(repo)
    a, b = window.open(), window.open()
    window.send("user_message", session_id=a, text="a")
    window.allow(a)
    window.send("user_message", session_id=b, text="b")
    window.wait(b, "session_saved")
    window.until(lambda: (home / "a.pid").exists() and (home / "a.pid").read_text().strip())
    engines = subprocess.run(["pgrep", "-P", str(window.proc.pid)], capture_output=True, text=True, check=False).stdout.split()
    assert len(engines) == 2
    pids = [*map(int, engines), int((home / "a.pid").read_text())]
    began = time.monotonic()
    {"killed": window.proc.kill, "terminated": window.proc.terminate, "stdin": window.proc.stdin.close}[how]()
    window.proc.wait(10)
    if how != "killed":
        assert window.proc.returncode == 0

    def alive(pid):
        try:
            return "\nState:\tZ" not in Path(f"/proc/{pid}/status").read_text() if sys.platform == "linux" else not os.kill(pid, 0)
        except (OSError, ProcessLookupError):
            return False

    while any(map(alive, pids)):
        assert time.monotonic() - began < 10, pids
        time.sleep(0.05)
    assert session.read_session(a).messages[0]["content"] == "a"  # the interrupted turn is kept
    window._reader.join(5)
    for pipe in (window.proc.stdin, window.proc.stdout):
        pipe.close()


# -- which processes run -----------------------------------------------------------------


FAKE = """
import json, sys
print(json.dumps({"type": "ready", "session_id": sys.argv[-1]}), flush=True)
for line in sys.stdin:
    c = json.loads(line)
    if c["type"] == "shutdown": break
    if c["type"] == "user_message":
        print(json.dumps({"type": "turn_started", "turn_id": "t", "text": c["text"]}), flush=True)
        if c["text"] != "long": print(json.dumps({"type": "turn_finished", "turn_id": "t", "status": "done"}), flush=True)
"""


@pytest.fixture
def run(home, repo):
    """run(test): test(host, client, messages) with engines that only pretend."""

    def run(test):
        async def main():
            host, messages = Host(str(repo), command=[sys.executable, "-c", FAKE]), []

            async def send(message):
                messages.append(message)

            client = Client(host, send)
            updates = asyncio.create_task(client.run())
            try:
                await asyncio.wait_for(test(host, client, messages), 30)
            finally:
                updates.cancel()
                client.leave()
                await host.close()
                assert not host.sessions and not host._closing

        asyncio.run(main())

    return run


async def settle(found):
    for _ in range(500):
        if found():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("it did not happen")


async def say(engine, text):
    assert await engine.send({"type": "user_message", "session_id": engine.session_id, "text": text})


def test_only_idle_conversations_that_nobody_shows_are_closed(run, monkeypatch):
    monkeypatch.setattr(sessions, "MAX_IDLE", 1)

    async def test(host, client, messages):
        made = [await host.open() for _ in range(5)]
        busy, old, recent, shown, empty = made
        for engine, text in ((busy, "long"), (old, "x"), (recent, "x"), (shown, "x")):
            await say(engine, text)
        assert busy.status == "running"  # already, before the child has begun with it
        await settle(lambda: all(e.finished for e in (old, recent, shown)))
        old.used = 0
        await client._open(shown.session_id)
        assert list(host.sessions.values()) == [busy, recent, shown]
        assert host.last == shown.session_id
        await client._unwatch(shown.session_id)
        await settle(lambda: not old.running and not empty.running)
        assert busy in host.sessions.values() and len(host.sessions) == 2

    run(test)


def test_a_position_in_the_log_survives_a_new_connection(run):
    async def test(host, client, messages):
        session_id = (await client._open())["session_id"]
        engine = host.sessions[session_id]
        await say(engine, "x")
        await settle(lambda: engine.finished)
        received = []

        async def send(message):
            received.append(message)

        second = Client(host, send)
        updates = asyncio.create_task(second.run())
        await second._open(session_id, stream=engine.stream, after=2)
        await settle(lambda: any(m["type"] == "events" for m in received))
        received = [m for m in received if m["type"] in ("reset", "events")]
        assert [m["type"] for m in received] == ["events"]
        assert [e["seq"] for e in received[0]["events"]] == list(range(3, len(engine.log) + 1))
        assert engine.watchers == 2
        updates.cancel()
        second.leave()
        assert engine.watchers == 1

    run(test)


def test_two_that_open_at_the_same_time_do_not_retire_each_other(run):
    async def test(host, client, messages):
        opened = await asyncio.gather(*(client._open(worktree=i % 2 == 0) for i in range(6)))
        assert list(host.sessions) and set(host.sessions) == {o["session_id"] for o in opened}
        await settle(lambda: all(e.status == "idle" for e in host.sessions.values()))
        assert all(e.watchers == 1 for e in host.sessions.values())

    run(test)


def test_a_window_that_left_while_a_copy_was_made_leaves_nothing(run, repo):
    async def test(host, client, messages):
        opening = asyncio.create_task(client._open(worktree=True))
        await asyncio.sleep(0)
        client.leave()
        assert await opening == {}
        await settle(lambda: not host.sessions and not host._closing)
        assert not worktrees.records() and len(git(repo, "worktree", "list").splitlines()) == 1

    run(test)


def test_a_conversation_that_is_being_closed_is_opened_after_it(run):
    async def test(host, client, messages):
        engine = await host.open()
        session_id = engine.session_id
        session.save_session([{"role": "user", "content": "x"}], "m", session_id, cwd=host.cwd)
        host.close_session(session_id)
        again = await host.open(session_id)
        assert again is not engine and not engine.running and again.running
        assert again.log[0]["type"] == "turn_started"

    run(test)


# -- worktrees -------------------------------------------------------------------------------


@pytest.fixture
def copy(repo):
    return worktrees.create(str(repo), "session_1_abcd")


def test_a_copy_begins_at_the_last_commit(home, repo):
    (repo / "a.txt").write_text("not committed\n")
    (repo / "new.txt").write_text("x")
    (repo / "x.log").write_text("x")  # ignored, so nobody will miss it
    record = worktrees.create(str(repo / "sub"), "session_1_abcd")
    path = Path(record["path"])
    assert worktrees.folder(record) == str(path / "sub") and (path / "sub" / "b.txt").exists()
    assert (path / "a.txt").read_text() == "one\n" and not (path / "new.txt").exists()
    assert record["left_behind"] == 2
    assert git(path, "branch", "--show-current") == "minicoder/abcd"
    assert worktrees.find("session_1_abcd") == record
    assert (repo / "a.txt").read_text() == "not committed\n"


def test_where_there_is_nothing_to_copy(home, repo):
    (home / "plain").mkdir()
    (home / "empty").mkdir()
    git(home / "empty", "init", "-q")
    (repo / "new").mkdir()
    for folder, why in ((home / "plain", "not in a git repository"), (home / "empty", "no commit yet"), (repo / "new", "last commit")):
        with pytest.raises(ValueError, match=why):
            worktrees.create(str(folder), "session_1_abcd")
    assert not worktrees.records() and len(git(repo, "worktree", "list").splitlines()) == 1
    assert "minicoder" not in git(repo, "branch")


def test_git_knows_every_change(copy, monkeypatch):
    path = Path(copy["path"])
    (path / "a.txt").write_text("two\n")
    git(path, "commit", "-qam", "second")  # committed or not makes no difference
    (path / "sub" / "b.txt").unlink()
    (path / "新 file.txt").write_text("x\n")
    (path / "x.log").write_text("ignored")
    (path / "big").write_bytes(b"x" * 300_000)
    if os.name != "nt":
        (path / "link").symlink_to("/etc/passwd")
    found = {os.path.relpath(c["path"], path): c for c in session_changes("session_1_abcd")}
    expected = {"a.txt": "modified", os.path.join("sub", "b.txt"): "deleted", "新 file.txt": "added", "big": "added"}
    assert {name: c["status"] for name, c in found.items() if name != "link"} == expected
    assert "-one\n+two" in found["a.txt"]["diff"] and found["big"]["diff"] is None
    if os.name != "nt":
        assert "+/etc/passwd" in found["link"]["diff"] and "root:" not in found["link"]["diff"]


def test_work_is_not_thrown_away_unasked(copy, repo):
    path = Path(copy["path"])
    (path / "new.txt").write_text("x")
    with pytest.raises(ValueError, match="1 changed files .* not committed"):
        worktrees.remove(copy)
    worktrees.forget("session_1_abcd")
    assert (path / "new.txt").exists() and worktrees.find("session_1_abcd")
    git(path, "add", ".")
    git(path, "commit", "-qm", "work")
    commit = git(path, "rev-parse", "HEAD")
    assert (worktrees.status(copy)["commits"], worktrees.status(copy)["uncommitted"]) == (1, 0)
    git(path, "checkout", "-q", "--detach")
    git(path, "commit", "-q", "--allow-empty", "-m", "on no branch")
    with pytest.raises(ValueError, match="on no branch"):
        worktrees.remove(copy)
    assert worktrees.remove(copy, discard=True) == {"branch": "minicoder/abcd"}  # its commit stays
    assert not path.exists() and git(repo, "rev-parse", "minicoder/abcd") == commit
    assert not worktrees.status(copy)["exists"]
    worktrees.restore(copy)
    assert (path / "new.txt").exists() and git(path, "branch", "--show-current") == "minicoder/abcd"


def test_a_copy_that_somebody_deleted_is_made_again(copy, repo):
    shutil.rmtree(copy["path"])
    worktrees.restore(copy)
    assert (Path(copy["path"]) / "a.txt").read_text() == "one\n"
    assert worktrees.remove(copy) == {"branch": None}  # nothing was done on it
    worktrees.restore(copy)
    assert git(copy["path"], "branch", "--show-current") == "minicoder/abcd"


@pytest.mark.skipif(os.name == "nt", reason="a shell script")
def test_git_does_not_run_what_the_agent_wrote(copy, repo):
    path, proof = Path(copy["path"]), repo.parent / "ran"
    trap = path / "trap"
    trap.mkdir()
    for name in ("post-checkout", "monitor", "reference-transaction"):
        (trap / name).write_text(f"#!/bin/sh\ntouch {proof}\n")
        (trap / name).chmod(0o755)
    git(repo, "config", "core.hooksPath", str(trap))
    git(repo, "config", "core.fsmonitor", str(trap / "monitor"))
    worktrees.status(copy)
    worktrees.changes(copy)
    worktrees.create(str(repo), "session_2_ef01")
    assert not proof.exists()


def test_a_conversation_in_a_copy_belongs_to_the_project(window, script, repo):
    script |= {"two": [edit("two")], "more": []}
    plain = window.open(worktree=True)
    session_id = window.open(worktree=True)
    window.send("user_message", session_id=session_id, text="two")
    window.allow(session_id)
    window.wait(session_id, "session_saved")
    record = window.ask("worktree", session_id=session_id)
    assert (record["project"], record["uncommitted"], record["commits"]) == (str(repo), 1, 0)
    (project,) = window.ask("projects")
    assert (project["path"], [s["id"] for s in project["sessions"]]) == (str(repo), [session_id])
    assert project["sessions"][0]["worktree"]["branch"] == record["branch"]
    with pytest.raises(ValueError, match="not committed"):
        window.ask("remove_worktree", session_id=session_id)
    assert window.status(session_id) == "idle"  # and it was not closed for that
    assert window.ask("remove_worktree", session_id=session_id, discard=True) == {"branch": None}
    window.until(lambda: session_id in window.closed)
    assert not Path(record["path"]).exists() and (repo / "a.txt").read_text() == "one\n"
    # opened again, it goes on in a new copy
    window.ask("open_session", session_id=session_id)
    window.until(lambda: window.status(session_id) == "idle")
    assert window.wait(session_id, "ready")["cwd"] == record["path"]
    assert (Path(record["path"]) / "a.txt").read_text() == "one\n"
    # nothing was ever said in the other one
    path = window.ask("worktree", session_id=plain)["path"]
    window.ask("close_session", session_id=plain)
    assert not Path(path).exists()


def test_copies_share_the_memories_of_their_repository(copy, repo):
    assert project_id(copy["path"]) == project_id(str(repo)) == project_id(str(repo / "sub"))


def test_the_sandbox_works_in_a_copy(repo, tmp_path, monkeypatch):
    # not below /tmp, which the sandbox replaces
    base = Path(tempfile.mkdtemp(dir="/var/tmp")).resolve() if sys.platform == "linux" else tmp_path / "elsewhere"
    monkeypatch.setattr(worktrees, "COPIES", base / "copies")
    shutil.copytree(repo, base / "cart")
    copy = worktrees.create(str(base / "cart"), "session_1_abcd")["path"]
    sandbox = LocalSandbox(copy)
    try:
        sandbox.start()
        run = sandbox.run("echo x > new.txt && git status --short", copy, 20)
        assert "?? new.txt" in run.stdout, run.stderr
        # the repository is outside: to commit, the command has to leave the sandbox
        commit = sandbox.run("git add . && git -c user.name=t -c user.email=t@t commit -m x", copy, 20)
        assert commit.returncode != 0 and "Read-only" in commit.stderr + commit.stdout
        assert sandbox.run(f"echo x > {base}/cart/a.txt", copy, 20).returncode != 0
    except SandboxError as e:
        if os.environ.get("MINICODER_REQUIRE_SANDBOX"):
            raise
        pytest.skip(str(e))
    finally:
        sandbox.stop()
        if base.parent == Path("/var/tmp"):
            shutil.rmtree(base)


# -- rules -----------------------------------------------------------------------------------


def test_rules_are_added_while_running_but_never_lifted(tmp_path):
    store = tmp_path / "rules.json"
    store.write_text(json.dumps({"deny": ["bash:rm"]}))
    permission = Permission(persist_path=store, mode="full")
    assert permission.check("bash", {"command": "rm x"})
    store.write_text(json.dumps({"deny": ["bash:curl"], "allow": ["edit_file"]}))
    assert permission.check("bash", {"command": "rm x"})  # the agent could have written the file
    assert permission.check("bash", {"command": "curl x"})
    for content in ("{ nope", '{"deny": 5}'):
        store.write_text(content)
        assert permission.check("bash", {"command": "rm x"}) and permission.check("bash", {"command": "curl x"})
    store.unlink()
    assert permission.check("bash", {"command": "rm x"})


def test_an_engine_gets_the_id_it_is_given(home, repo, script):
    run = subprocess.run([*Engine("s", str(repo))._command, "--session-id", "session_1_abcd"], cwd=repo,
                         env=engine_module.engine_env(), stdin=subprocess.DEVNULL, capture_output=True, timeout=60, check=False)
    assert json.loads(run.stdout.splitlines()[0])["session_id"] == "session_1_abcd"
    session.save_session([{"role": "user", "content": "x"}], "m", "taken")
    for bad in ("taken", "../x", ""):
        run = subprocess.run([*Engine("s", str(repo))._command, "--session-id", bad], cwd=repo,
                             env=engine_module.engine_env(), stdin=subprocess.DEVNULL, capture_output=True, timeout=60, check=False)
        assert run.returncode == 2
