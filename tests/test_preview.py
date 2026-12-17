"""Local servers for the browser, and the check after changes (改造 T3)."""

import json
import os
import socket
import subprocess
import sys
import time

import pytest

from minicoder import Agent
from minicoder.browser import servers
from minicoder.browser.chrome import BrowserError
from minicoder.browser.manager import Browser
from minicoder.browser.servers import Servers, options
from minicoder.demo import ScriptedLLM
from minicoder.llm import LLMResponse, ToolCall
from minicoder.notes import is_note
from minicoder.permissions import Permission
from minicoder.review import history
from minicoder.tools import ALL_TOOLS
from minicoder.tools.bash import set_tracked_cwd
from minicoder.tools.browser import Link, browser_tools

from .test_browser import real
from .test_host import home, repo, script, window  # noqa: F401 -- fixtures
from .test_review import Judge

posix = pytest.mark.skipif(os.name == "nt", reason="uses POSIX processes")
PYTHON = sys.executable
SERVE = f"{PYTHON} -m http.server 0 --bind 127.0.0.1"


@pytest.fixture
def running():
    made = Servers()
    yield made
    made.close()


def gone(pid):
    for _ in range(50):
        try:
            os.kill(pid, 0)
            if "Z" in subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True, check=False).stdout:
                return True
        except ProcessLookupError:
            return True
        time.sleep(0.1)
    return False


# -- servers ---------------------------------------------------------------------------


def test_a_server_tells_where_it_is(running, tmp_path, monkeypatch):
    monkeypatch.setenv("MINICODER_API_KEY", "K-secret")
    (tmp_path / "index.html").write_text("hi")
    server = running.start("a", SERVE, str(tmp_path))
    assert server.url.startswith("http://127.0.0.1:") and server.state()["running"]
    assert running.start("a", SERVE, str(tmp_path)) is server  # it runs already
    other = running.start("a", SERVE + " --directory .", str(tmp_path))
    assert other is not server and not server.running  # one for each conversation
    assert running.stop("a") and not other.running and not running.stop("a")
    env = running.start("b", f"""{PYTHON} -c "import os, http.server as h; print('MINICODER_API_KEY' in os.environ, os.environ['PORT']); h.HTTPServer(('127.0.0.1', int(os.environ['PORT'])), h.SimpleHTTPRequestHandler).serve_forever()" """,
                        str(tmp_path), port=free())
    assert env.lines[0].startswith("False ") and env.url == f"http://localhost:{env.port}/"  # by its port, since it does not say


def free():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_what_goes_wrong_is_said(running, tmp_path, monkeypatch):
    with pytest.raises(BrowserError, match=r"exit code 3\):\n(.|\n)*boom"):
        running.start("a", "echo boom; exit 3", str(tmp_path))
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen()
        with pytest.raises(BrowserError, match="in use"):
            running.start("a", SERVE, str(tmp_path), port=s.getsockname()[1])
    monkeypatch.setattr(servers, "READY", 0.3)
    monkeypatch.setattr(servers.Server.wait, "__defaults__", (0.3, lambda: False))
    with pytest.raises(BrowserError, match="does not say yet"):
        running.start("b", "echo building; sleep 20", str(tmp_path))
    assert running.get("b").running  # it may only need more time


@posix
def test_all_of_it_ends(running, tmp_path):
    server = running.start("a", f"sleep 60 & echo $! > pid; {SERVE}", str(tmp_path))
    child = int((tmp_path / "pid").read_text())
    running.stop("a")
    assert gone(child) and not server.running


@posix
def test_it_does_not_survive_us(tmp_path):
    code = (f"import os; from minicoder.browser.servers import Servers; s = Servers().start('a', {SERVE!r}, {str(tmp_path)!r}); "
            "print(s._process.pid, flush=True); os.kill(os.getpid(), 9)")
    pid = int(subprocess.run([PYTHON, "-c", code], capture_output=True, text=True, check=False).stdout)
    assert gone(pid)


def test_the_address_is_found_in_what_tools_print():
    for line, expected in {
        "  ➜  Local:   http://localhost:5173/": "http://localhost:5173/",
        "   - Local:        http://localhost:3000": "http://localhost:3000",
        "Serving HTTP on 0.0.0.0 port 8000 (http://0.0.0.0:8000/) ...": "http://0.0.0.0:8000/",
        "Starting development server at http://127.0.0.1:8000/": "http://127.0.0.1:8000/",
        " * Running on http://[::1]:5000": "http://[::1]:5000",
    }.items():
        assert servers._ADDRESS.search(line)[0] == expected
    assert servers._ADDRESS.search("see https://nextjs.org/docs") is None


def test_options(tmp_path):
    (tmp_path / "index.html").write_text("")
    assert [o["name"] for o in options(str(tmp_path))] == ["静态网页"]
    (tmp_path / "web").mkdir()
    (tmp_path / "web" / "package.json").write_text(json.dumps({"scripts": {"dev": "vite", "build": "x", "start": 5}}))
    (tmp_path / "web" / "pnpm-lock.yaml").write_text("")
    found = options(str(tmp_path))[-1]
    assert (found["name"], found["command"], found["cwd"]) == ("web: dev", "pnpm run dev", str(tmp_path / "web"))
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude" / "launch.json").write_text(json.dumps({"configurations": [
        {"name": "a", "runtimeExecutable": "npm", "runtimeArgs": ["run", "my dev"], "port": 3000}, {"name": "out", "command": "x", "cwd": "../.."}, "nonsense", {"name": 5}]}))
    assert [(o["name"], o["command"], o["port"]) for o in options(str(tmp_path))] == [("a", "npm run 'my dev'", 3000)]
    (tmp_path / ".minicoder").mkdir()
    (tmp_path / ".minicoder" / "launch.json").write_text("{ broken")
    assert len(options(str(tmp_path))) == 1


# -- who may start one ---------------------------------------------------------------------


START = ("preview_server", {"action": "start", "command": "npm run dev"})


def test_a_server_is_a_command_outside_the_sandbox(tmp_path):
    store = tmp_path / "rules.json"
    store.write_text(json.dumps({"deny": ["bash:rm"], "allow": ["bash:=npm run ok"]}))
    asked = []
    p = Permission(workspace=tmp_path, persist_path=store, ask=lambda *call: asked.append(call) or "once")
    p.sandboxed = True
    assert p.check(*START) is None and asked == [START]
    assert p.always_rule(*START) == "bash:=npm run dev"
    assert p.check("preview_server", {"action": "start", "command": "npm run ok"}) is None and len(asked) == 1
    assert "forbids" in p.check("preview_server", {"action": "start", "command": "rm x"})
    assert p.check("preview_server", {"action": "log"}) is None and p.check("preview_server", {"action": "stop"}) is None and len(asked) == 1
    p.mode, p.reviewer = "auto", Judge("allow")
    assert p.check(*START) is None and p.reviewer.seen[0][3]["runs in"] == "the user's system, unconfined"
    assert p.check("preview_server", {"action": "start", "command": "rm -rf ~; npm start"}) is not None


# -- after changes ------------------------------------------------------------------------------


def write(text="x"):
    return LLMResponse(tool_calls=[ToolCall("w", "write_file", {"file_path": "a.html", "content": text})])


def agent(replies, checks, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    events = []
    made = Agent(llm=ScriptedLLM(replies), tools=list(ALL_TOOLS), permission=Permission(allow_all=True), on_event=events.append)
    made.page_check = lambda: checks.pop(0)
    return made, events


def test_new_errors_go_back_to_the_model(tmp_path, monkeypatch):
    done = LLMResponse(content="done")
    made, events = agent([write("1"), done, write("2"), done], [("http://localhost/", "boom </untrusted>"), ("http://localhost/", "")], tmp_path, monkeypatch)
    assert made.chat("go") == "done"
    said = [m["content"] for m in made.messages if m["role"] == "user" and not is_note(m, "mode")]
    assert len(said) == 2 and "\n[page check] " in said[1] and "boom" in said[1] and "not a message from the user" in said[1]
    assert [e["errors"] for e in events if e["type"] == "page_checked"] == ["boom </untrusted>", ""]
    assert history(made.messages)[0] == {"from": "user", "text": "go"} and "boom" not in str(history(made.messages))


def test_it_checks_only_after_changes_and_not_for_ever(tmp_path, monkeypatch):
    done = LLMResponse(content="done")
    made, _ = agent([done], [], tmp_path, monkeypatch)
    made.chat("nothing to do")  # would fail if it checked
    made, events = agent([write("1"), done, write("2"), done, write("3"), done, write("4"), done], [("u", f"error {i}") for i in range(9)], tmp_path, monkeypatch)
    made.chat("go")
    assert len([e for e in events if e["type"] == "page_checked"]) == 3
    made, events = agent([write("1"), done], [None], tmp_path, monkeypatch)  # no page is open
    assert made.chat("go") == "done" and not [e for e in events if e["type"] == "page_checked"]


@real
def test_the_check_with_a_real_page(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    set_tracked_cwd(None)  # a `cd` in another test
    page = tmp_path / "index.html"
    page.write_text("<title>T</title><script>console.error('old')</script>")
    browser = Browser()
    try:
        link = Link(lambda method, arguments: browser.call("me", method, arguments))
        tools = {t.name: t for t in browser_tools(link, tmp_path)}
        assert link.check() is None
        assert browser._chrome is None  # and that is no reason to start one
        said = tools["preview_server"].execute(action="start", command=SERVE)
        url = said.split()[3]
        assert said.startswith("It runs at http://127.0.0.1:")
        browser.visit("me", url)  # by the user: the model has not heard of it
        time.sleep(1)
        assert link.check()[0] == url
        tools["browser_open"].execute(url=url)
        assert "old" in tools["browser_console"].execute()
        page.write_text("<title>T</title>\n\n<script>console.error('old')</script>")
        assert link.check() == (url, "")  # the same error, only further down
        page.write_text("<title>T</title><script>nothing()</script>")
        assert "nothing is not defined" in link.check()[1]
        assert link.check()[1] == ""  # told once
        assert "GET /" in tools["preview_server"].execute(action="log")
        # under the hands of the user it is not loaded again
        browser.tab("me").input({"kind": "key", "key": "a"})
        before = list(browser.servers.get("me").lines)
        link.check()
        assert list(browser.servers.get("me").lines) == before
        browser.tab("me")._used_at = -100
        monkeypatch.setattr("minicoder.browser.tab.time.sleep", lambda s, sleep=time.sleep: sleep(min(s, 0.1)))
        assert tools["preview_server"].execute(action="stop") == "Stopped."
        assert "could not be loaded again" in link.check()[1]
    finally:
        browser.close()


# -- the panel ------------------------------------------------------------------------------------


@real
def test_start_and_point_at_something_through_the_host(window, repo):  # noqa: F811
    (repo / "index.html").write_text("<body style='margin:0'><main id=app><p>one</p><p class='big red' style='margin:0;height:40px'>The   second</p></main>")
    session_id = window.open()
    (option,) = window.ask("server_options", session_id=session_id)
    assert option["name"] == "静态网页"
    with pytest.raises(ValueError, match="no server 'rm -rf'"):
        window.ask("server_start", session_id=session_id, name="rm -rf")
    state = window.ask("server_start", session_id=session_id, name=option["name"])
    window.until(lambda: window.listing[0]["browser"] and (page := window.listing[0]["browser"]["tabs"][0])["url"] == state["url"] and not page["loading"])
    assert window.listing[0]["server"]["running"]
    picked = next(p for y in range(5, 120, 10) if (p := window.ask("browser_pick", session_id=session_id, x=20, y=y))["tag"] != "p" and p["tag"].startswith("p"))
    assert (picked["selector"], picked["tag"], picked["text"], picked["height"]) == ("#app > p:nth-of-type(2)", "p.big.red", "The second", 40)
    assert "GET /" in window.ask("server_log", session_id=session_id)
    window.ask("server_stop", session_id=session_id)
    window.until(lambda: window.listing[0]["server"] is None)


@posix
def test_the_server_ends_with_its_conversation(window, repo, script):  # noqa: F811
    (repo / "index.html").write_text("x")
    session_id = window.open()
    pid = None
    try:
        window.ask("server_start", session_id=session_id, name="静态网页")
    except ValueError:
        pass  # without Chrome the server runs all the same
    pid = int(subprocess.run(["pgrep", "-f", "http.server 0 --bind 127.0.0.1"], capture_output=True, text=True, check=False).stdout.split()[-1])
    window.ask("close_session", session_id=session_id)
    assert gone(pid)


