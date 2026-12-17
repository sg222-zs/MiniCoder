"""The browser (改造 T1): a real Chrome, and who may send it where."""

import base64
import http.server
import json
import os
import re
import subprocess
import threading
import time

import pytest

from minicoder import Agent
from minicoder.browser import chrome
from minicoder.browser.chrome import BrowserError
from minicoder.browser.manager import Browser
from minicoder.demo import ScriptedLLM
from minicoder.llm import LLMResponse, ToolCall
from minicoder.permissions import Permission
from minicoder.tools.agent import AgentTool
from minicoder.tools.browser import Link, browser_tools

from .test_host import home, repo, script, window  # noqa: F401 -- fixtures
from .test_review import Judge

try:
    chrome.find()
    HAVE = True
except BrowserError:
    HAVE = False
real = pytest.mark.skipif(not HAVE, reason="needs Chrome or Edge")

PAGES = {
    "/": """<title>Shop</title><h1>Cart</h1><label>Amount <input id=n value=1></label> <input type=password aria-label=Secret>
        <button onclick="o.textContent='Sum '+n.value*9">Add up</button><p id=o></p>
        <select aria-label=Size><option>Small<option>Large</select><label><input type=checkbox> Gift</label>
        <input type=date aria-label=Day><button disabled>Off</button><button style="display:none">Ghost</button>
        <button onclick="console.error('broken', 42); fetch('/missing'); nothing()">Fail</button>
        <button onclick="if (confirm('Really?')) o.textContent='gone'">Delete</button>
        <a href="/next">Next</a> <a href="/next" target=_blank>Window</a> <a href="http://other.test:PORT/next">Elsewhere</a>
        <a href="/hop">Hop</a> <a href="/file.zip" download>Load</a>
        <div style="position:relative"><button>Under</button><div id=veil style="position:absolute;inset:0;background:#0008">Cookies?</div></div>
        <script>setTimeout(() => fetch('/slow').then(r => r.text()).then(t => document.body.append(t)), 50)</script>""",
    "/next": "<title>Next</title><h2>Second page</h2><p>Hello</p>",
    "/slow": "late text",
    "/inner": "<button onclick=\"this.textContent='Pressed'\">Inside</button>",
    "/frames": "<h1>Outer</h1><div style='height:90px'></div><iframe src='/inner' title=same></iframe><iframe src='http://other.test:PORT/inner' title=foreign></iframe>",
    "/long": "<title>Long</title>" + "".join(f"<p>line {i} {'x' * 60}</p>" for i in range(600)) + "<button>The end</button>",
}


class Site(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.seen.append((self.headers["Host"].split(":")[0], self.path))
        if self.path == "/hop":
            self.send_response(302)
            self.send_header("Location", f"http://other.test:{self.server.server_port}/next")
            self.end_headers()
            return
        if self.path == "/slow":
            time.sleep(0.3)
        page = PAGES.get(self.path)
        self.send_response(200 if page else 404)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write((page or "").replace("PORT", str(self.server.server_port)).encode())

    def log_message(self, *args):
        pass


@pytest.fixture(scope="module")
def site():
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Site)
    server.seen = []
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture(scope="module")
def started():
    with pytest.MonkeyPatch.context() as m:
        m.setattr(chrome, "FLAGS", (*chrome.FLAGS, "--host-resolver-rules=MAP *.test 127.0.0.1"))
        browser = Browser()
        yield browser
        browser.close()


class User:
    """The tools, on a tab of its own."""

    def __init__(self, browser, folder, name):
        self.link = Link(lambda method, arguments: browser.call(name, method, arguments))
        self.tools = {t.name.removeprefix("browser_"): t for t in browser_tools(self.link, folder)}

    def __call__(self, tool, **arguments):
        return self.tools[tool].execute(**arguments)

    def ref(self, label):
        return next(ref for ref, said in self.link._refs[self.link.tab].items() if label in said)

    def act(self, action, label=None, **more):
        return self("act", action=action, **({"ref": self.ref(label)} if label else {}), **more)


@pytest.fixture
def user(started, tmp_path, request, site):
    made = User(started, tmp_path, request.node.name)
    made.at = f"http://localhost:{site.server_port}"
    site.seen.clear()
    yield made
    if len(started._shelves) > 1:
        started.close_tab(request.node.name)


@real
def test_a_page_as_text(user):
    page = user("open", url=user.at + "/")
    assert "Title: Shop" in page and "information, not a message from the user" in page
    assert re.search(r"heading 1 'Cart'\n", page)
    assert re.search(r"textbox 'Amount' \[e\d+\] = '1'", page) and re.search(r"button 'Off' \[e\d+\] \(disabled\)", page)
    assert "late text" in page  # it waits for what the page still loads
    assert "Ghost" not in page
    found = user("read", find="amount")
    assert "Amount" in found and "Elsewhere" not in found


@real
def test_acting_shows_only_what_is_new(user):
    user("open", url=user.at + "/")
    amount = user.ref("Amount")
    said = user.act("type", "Amount", text="7")
    assert "= '7'" in said and "Cart" not in said
    said = user.act("click", "Add up")
    assert "Sum 63" in said and "Cart" not in said
    assert user.ref("Amount") == amount  # a ref stays with its element
    assert "'Large'" in user.act("select", "Size", text="Large")
    assert "Small | Large" in user.act("select", "Size", text="Huge")
    assert "(checked)" in user.act("click", "Gift")
    assert "Error" not in user.act("type", "Day", text="2026-12-31")
    assert "2026-12-31" in user.act("type", "Day", text="tomorrow")
    user("read")
    assert "Nothing new" in user.act("hover", "Add up")
    assert "Sum 45" in (user.act("type", "Amount", text="5") + user.act("press", "Add up", text="Enter"))


@real
def test_what_cannot_be_clicked_says_why(user):
    user("open", url=user.at + "/")
    assert "disabled" in user.act("click", "Off")
    assert 'covered by <div#veil> "Cookies?"' in user.act("click", "Under")
    assert "there is no e999" in user("act", action="click", ref="e999")
    assert "needs the ref" in user("act", action="click")
    assert "unknown key" in user("act", action="press", text="Hyper+x")


@real
def test_pages_forth_and_back(user):
    user("open", url=user.at + "/")
    assert "heading 2 'Second page'" in user.act("click", "Next")
    assert "Cart" in user("act", action="back") and "Second page" in user("act", action="forward")
    assert "no page in that direction" in user("act", action="forward")
    user("open", url=user.at + "/")
    said = user.act("click", "Window")  # target=_blank
    assert "Second page" in said and "opened in this tab instead" in said and "tab 1" not in said  # one tab needs no number


@real
def test_tabs_have_numbers_and_refs_know_theirs(user, started, request):
    me = request.node.name
    user("open", url=user.at + "/")
    old = user.ref("Add up")
    said = user("open", url=user.at + "/inner", tab=0)
    assert f"This is tab 2. Open are:\n1: {user.at}/\n2: {user.at}/inner" in said
    assert started.state(me)["front"] == 2
    assert "Sum 9" in user("act", action="click", ref=old)  # the ref says which one
    assert started.state(me)["front"] == 1
    assert "Pressed" in user("act", action="click", ref=next(iter(user.link._refs[2])))
    started.show(me, 1)  # the user looks at the other one
    assert "Cart" in user("read") and "Pressed" in user("read", tab=2)
    assert "there is no tab 7" in user("read", tab=7)
    user("open", url=user.at + "/next")  # the model replaces its own page
    assert [t["id"] for t in started.state(me)["tabs"]] == [1, 2]
    started.visit(me, user.at + "/long", 0)
    started.close_tab(me, 2)
    started.close_tab(me, 1)
    user("open", url=user.at + "/next")  # and not that of the user
    assert [t["id"] for t in started.state(me)["tabs"]] == [3, 4]
    user("open", url=user.at + "/long")  # it is open already
    assert started.state(me)["front"] == 3 and len(started.state(me)["tabs"]) == 2
    started.close_tab(me, 3)
    assert started.state(me)["front"] == 4


@real
def test_there_is_a_limit_to_tabs(user, started, monkeypatch):
    monkeypatch.setattr("minicoder.browser.manager.MAX_TABS", 2)
    for _ in range(2):
        user("open", url=user.at + "/next", tab=0)
    said = user("open", url=user.at + "/next", tab=0)
    assert "that is the limit" in said and "2: " in said


@real
@pytest.mark.parametrize("link", ["Elsewhere", "Hop"])
def test_a_page_cannot_lead_to_another_site(user, site, link):
    user("open", url=user.at + "/")
    said = user.act("click", link)
    assert "another site, which was not opened: http://other.test" in said and user.link.host({}) == "localhost"
    assert ("other.test", "/next") not in site.seen
    user.link.anywhere = lambda: True
    user("open", url=user.at + "/")
    assert "Second page" in user.act("click", link) and user.link.host({}) == "other.test"


@real
def test_an_action_is_only_for_the_site_it_was_allowed_on(user, started, request):
    user("open", url=user.at + "/")
    with pytest.raises(BrowserError, match="page has changed"):
        started.call(request.node.name, "act", {"action": "click", "ref": user.ref("Add up"), "host": "bank.test"})


@real
def test_dialogs_do_not_hold_anything_up(user):
    user("open", url=user.at + "/")
    said = user.act("click", "Delete")
    assert "Really?" in said and "dismissed" in said
    said = user.act("click", "Delete", accept_dialogs=True)
    assert "accepted" in said and "\ngone\n" in said


@real
def test_passwords_are_for_the_user(user, site):
    user("open", url=user.at + "/")
    assert "Error" not in user.act("type", "Secret", text="test")  # their own project
    user("open", url=f"http://shop.test:{site.server_port}/")
    assert "ask the user to sign in" in user.act("type", "Secret", text="x")


@real
def test_the_console_and_failed_requests(user):
    user("open", url=user.at + "/")
    assert user("console").startswith("No errors and no warnings.")
    user.act("click", "Fail")
    said = user("console")
    assert "error [console]: broken 42" in said and "nothing is not defined" in said and "404" in said and "/missing" in said


@real
@pytest.mark.parametrize("frame", ["same", "foreign"])
def test_frames(user, frame):
    said = user("open", url=user.at + "/frames")
    assert said.count("button 'Inside'") == 2
    refs = [ref for ref, label in user.link._refs[user.link.tab].items() if "Inside" in label]
    said = user("act", action="click", ref=refs[frame == "foreign"])
    assert "button 'Pressed'" in said
    assert user("read").count("'Inside'") == 1


@real
def test_a_long_page_comes_in_parts(user):
    first = user("open", url=user.at + "/long")
    assert len(first) < 14_000
    offset = int(re.search(r"browser_read offset=(\d+)", first)[1])
    assert f"line {offset} " in user("read", offset=offset)
    assert "The end" in user("read", find="the end")


@real
def test_a_picture(user):
    user("open", url=user.at + "/long")
    result = user("screenshot")
    path = result.attachments[0]["path"]
    with open(path, "rb") as f:
        assert f.read(3) == b"\xff\xd8\xff"
    assert os.path.getsize(user("screenshot", full=True).attachments[0]["path"]) > os.path.getsize(path)


@real
def test_addresses_that_are_not_for_it(user):
    for bad in ("file:///etc/passwd", "chrome://settings", "javascript:alert(1)", "nonsense"):
        assert "Error" in user("open", url=bad)
    assert "Is the server running" in user("open", url="http://localhost:1/")
    assert "Error: no page is open" in User(Browser(), None, "x")("read")


@real
def test_it_ends_with_the_last_page_and_after_a_crash_there_is_another(site):
    browser, url = Browser(), f"http://localhost:{site.server_port}/next"
    try:
        browser.call("a", "open", {"url": url})
        browser.call("b", "open", {"url": url})
        process, folder = browser._chrome._process, browser._chrome._temporary
        browser.close_tab("a")
        assert process.poll() is None
        process.kill()
        process.wait()
        for _ in range(50):
            if browser._chrome.closed:
                break
            time.sleep(0.1)
        with pytest.raises(BrowserError, match="no page is open"):
            browser.call("b", "read", {})
        assert not os.path.exists(folder)
        assert browser.call("b", "open", {"url": url})["title"] == "Next"
        process = browser._chrome._process
        browser.close_tab("b")
        assert process.poll() is not None and browser._chrome is None
    finally:
        browser.close()


@real
@pytest.mark.skipif(os.name == "nt", reason="needs ps")
def test_it_does_not_survive_us(site, tmp_path):
    code = ("import os; from minicoder.browser.manager import Browser; b = Browser(); "
            f"b.call('a', 'open', {{'url': 'http://localhost:{site.server_port}/next'}}); print(b._chrome._temporary, flush=True); os.kill(os.getpid(), 9)")
    folder = subprocess.run([os.sys.executable, "-c", code], capture_output=True, text=True, check=False).stdout.strip()
    assert folder
    for _ in range(100):
        left = subprocess.run(["ps", "-eo", "args"], capture_output=True, text=True, check=False).stdout
        if folder not in left:
            return
        time.sleep(0.1)
    pytest.fail("Chrome is still running")


def test_without_a_browser_the_user_hears_what_to_do(monkeypatch):
    monkeypatch.delenv("MINICODER_CHROME", raising=False)
    monkeypatch.setattr(chrome, "PLACES", ())
    monkeypatch.setattr(chrome.shutil, "which", lambda name: None)
    with pytest.raises(BrowserError, match="install Google Chrome"):
        chrome.find()


# -- who may send it where ------------------------------------------------------------------


OPEN = ("browser_open", {"url": "https://docs.example.com/x"})
CLICK = ("browser_act", {"action": "click", "ref": "e1"})


def permission(tmp_path, url="https://docs.example.com/x", **more):
    made = Permission(workspace=tmp_path, **more)
    made.browser = Link(lambda *_: {})
    made.browser.url, made.browser._refs = url, {None: {"e1": "button 'Buy'"}}
    return made


def test_local_pages_are_free_and_others_ask(tmp_path):
    asked = []
    p = permission(tmp_path, ask=lambda *call: asked.append(call) or "once")
    for url in ("http://localhost:3000/", "http://127.0.0.1:8000", "http://app.localhost"):
        assert p.check("browser_open", {"url": url}) is None
    assert p.check("browser_read", {}) is None and asked == []
    assert p.check(*OPEN) is None and p.check(*CLICK) is None and len(asked) == 2
    p.browser.url = "http://localhost:3000/"
    assert p.check(*CLICK) is None and len(asked) == 2
    for url in ("http://localhost.evil.com", "http://127.0.0.1.evil.com", "http://192.168.1.1", "http://2130706433"):
        p.check("browser_open", {"url": url})
    assert len(asked) == 6


def test_rules_for_sites(tmp_path):
    store = tmp_path / "rules.json"
    store.write_text(json.dumps({"allow": ["browser_open:docs.example.com", "web_fetch:other.com"], "deny": ["web_fetch:evil.com"]}))
    p = permission(tmp_path, persist_path=store)
    assert p.check(*OPEN) is None  # to look is not to act
    assert p.check(*CLICK) is not None
    assert p.check("browser_open", {"url": "https://other.com"}) is not None
    assert "forbids" in p.check("browser_open", {"url": "https://www.evil.com"})
    p.browser.url = "https://evil.com/x"
    p.mode = "full"
    assert "forbids" in p.check(*CLICK)
    assert permission(tmp_path).always_rule(*CLICK) == "browser_act:docs.example.com"


def test_the_reviewer_hears_what_would_be_clicked(tmp_path):
    p = permission(tmp_path, mode="auto")
    p.reviewer = Judge("block")
    assert "because block" in p.check(*CLICK)
    facts = p.reviewer.seen[0][3]
    assert (facts["page"], facts["element"]) == ("https://docs.example.com/x", "button 'Buy'")


def test_one_page_means_one_after_the_other(tmp_path):
    order = []

    def call(method, arguments):
        time.sleep(0.05 if not order else 0)
        order.append(arguments.get("url") or arguments.get("action") or method)
        return {"url": "http://localhost/", "title": "", "lines": ["x"], "labels": {}, "notes": [], "new": [], "gone": 0}

    p = Permission(allow_all=True)
    tools = [*browser_tools(Link(call), tmp_path), AgentTool()]
    calls = [ToolCall("1", "browser_open", {"url": "http://localhost/"}), ToolCall("2", "browser_act", {"action": "reload"}), ToolCall("3", "browser_read", {})]
    agent = Agent(llm=ScriptedLLM([LLMResponse(tool_calls=calls), LLMResponse(content="ok")]), tools=tools, permission=p)
    agent.chat("go")
    assert order == ["http://localhost/", "reload", "read"]
    assert not [t for t in tools[-1]._new_subagent().tools if t.name.startswith("browser_")]
    agent.plan_mode = True
    assert agent._permit(ToolCall("1", "browser_read", {})) is None and "Plan mode" in agent._permit(ToolCall("1", *CLICK))


# -- through the host ---------------------------------------------------------------------------


@real
def test_tools_of_a_conversation_use_the_browser_of_the_host(home, repo, script, site, monkeypatch):  # noqa: F811
    from .test_host import Window
    monkeypatch.setenv("MINICODER_BROWSER", "1")
    url = f"http://localhost:{site.server_port}/"
    script["look"] = [[("browser_open", {"url": url})], [("browser_act", {"action": "click", "ref": "e3"})], [("browser_screenshot", {})], "done"]
    script["buy"] = [[("browser_open", {"url": "https://docs.example.com"})], "ok"]
    window = Window(repo)  # noqa: F811
    try:
        session_id = window.open()
        window.send("user_message", session_id=session_id, text="look")
        ended = window.wait(session_id, "turn_finished")
        assert ended["status"] == "done", ended
        results = [e for e in window.logs[session_id] if e["type"] == "tool_finished"]
        assert [r["status"] for r in results] == ["ok"] * 3, results
        assert "Sum 9" in results[1]["result"] and results[2]["attachments"]
        picture = window.ask("picture", session_id=session_id, file=results[2]["attachments"][0]["id"])
        assert picture["type"] == "image/jpeg" and base64.b64decode(picture["data"])
        assert not any("browser_re" in e["type"] for e in window.logs[session_id])  # nothing of the traffic is in the log
        window.send("user_message", session_id=session_id, text="buy")
        request = window.wait(session_id, "approval_requested")
        assert request["always"] == "browser_open:docs.example.com"
        window.send("approval_response", session_id=session_id, request_id=request["request_id"], decision="deny")
        window.wait(session_id, "turn_finished", 1)
        assert (home / "home" / ".minicoder" / "browser").is_dir()
    finally:
        window.proc.stdin.close()
        assert window.proc.wait(30) == 0
        window.proc.stdout.close()


# -- the panel --------------------------------------------------------------------------------------


class Eyes:
    """Somebody who looks at a tab and says so after every picture."""

    def __init__(self, tab, width=600, height=500, scale=1):
        self.tab, self.pictures = tab, []
        tab.watch(self, self.look, width, height, scale)

    def look(self, picture):
        self.pictures.append(picture)
        self.tab.seen()

    def until(self, found, seconds=8):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if result := found():
                return result
            time.sleep(0.03)
        raise AssertionError("did not happen")


def at(user, label):
    tab = user.tab
    return dict(zip("xy", tab._aim(user.ref(label))))


@pytest.fixture
def eyes(user, started, request):
    user("open", url=user.at + "/")
    user.tab = started.tab(request.node.name)
    return Eyes(user.tab)


@real
def test_the_panel_shows_the_page_and_the_user_can_use_it(user, eyes):
    tab = user.tab
    eyes.until(lambda: eyes.pictures)
    picture = eyes.pictures[-1]
    assert base64.b64decode(picture["data"])[:2] == b"\xff\xd8" and (picture["width"], picture["height"]) == (600, 500)
    place = at(user, "Amount")
    for kind in ("down", "up"):
        tab.input({"kind": kind, **place, "button": "left", "count": 2})  # selects the word
    tab.input({"kind": "key", "key": "4", "code": "Digit4", "number": 52})
    tab.input({"kind": "text", "text": "2"})
    button = at(user, "Add up")
    for kind in ("down", "up"):
        tab.input({"kind": kind, **button, "button": "left"})
    eyes.until(lambda: "Sum 378" in user("read"))
    assert "42" in user("read", find="amount")
    seen = len(eyes.pictures)
    user.act("type", "Amount", text="1")
    user.act("click", "Add up")  # the user sees what the model does, and where
    eyes.until(lambda: len(eyes.pictures) > seen and eyes.pictures[-1]["pointer"][2] == 1)
    for _ in range(2):  # opened again, it shows the page, also if that has not changed
        tab.unwatch(eyes)
        assert tab._viewers == {}
        time.sleep(0.3)
        eyes = Eyes(tab)
        eyes.until(lambda again=eyes: again.pictures)


@real
def test_a_list_is_drawn_by_the_panel(user, eyes):
    place = at(user, "Size")
    found = user.tab.input({"kind": "down", **place, "button": "left"})
    assert [o["label"] for o in found["options"]] == ["Small", "Large"] and found["index"] == 0
    user.tab.input({"kind": "choose", "index": 1})
    assert "'Large'" in user("read", find="size")


@real
def test_the_user_may_go_where_the_model_may_not(user, eyes, site):
    tab = user.tab
    place = at(user, "Elsewhere")
    for kind in ("down", "up"):
        tab.input({"kind": kind, **place, "button": "left"})
    eyes.until(lambda: "other.test" in tab.url)
    assert tab.state()["url"].startswith("http://other.test")
    said = user("act", action="reload")  # allowed for the page before
    assert "page has changed" in said
    tab.go("open", user.at + "/")
    with pytest.raises(BrowserError, match="must begin with"):
        tab.go("open", "file:///etc/passwd")


@real
def test_a_click_of_the_user_opens_a_window_beside(user, eyes, started, request):
    me = request.node.name
    for kind in ("down", "up"):
        user.tab.input({"kind": kind, **at(user, "Window"), "button": "left"})
    eyes.until(lambda: len(started.state(me)["tabs"]) == 2 and started.state(me)["tabs"][1]["url"].endswith("/next"))
    assert started.state(me)["front"] == 2 and user.tab.url.endswith("/")
    eyes.until(lambda: [t["title"] for t in started.state(me)["tabs"]] == ["Shop", "Next"])  # nobody has read it
    started.visit(me, user.at + "/inner", 2)
    eyes.until(lambda: started.state(me)["tabs"][1]["title"] == "")  # this one has none


@real
def test_a_picture_of_a_part_is_of_what_is_in_sight(user, eyes):
    tab = user.tab
    run = lambda code: tab._chrome.call("Runtime.evaluate", tab.session, expression=code, returnByValue=True)["result"].get("value")
    run("document.body.innerHTML = '<div style=\"height:3000px;background:red\"></div><p id=x style=\"height:50px;width:80px;margin:0;background:lime\"></p>'; scrollTo(0, 2700)")
    box = run("(({x, y, width, height}) => ({x, y, width, height}))(x.getBoundingClientRect())")
    assert box["y"] < 500
    color = _color(tab, tab.picture(**box))
    assert color[1] > 200 and color[0] < 60, color
    assert _color(tab, tab.picture())[0] > 200
    with pytest.raises(BrowserError, match="not in sight"):
        tab.picture(0, 900, 50, 50)


@real
def test_a_dialog_for_the_user_waits_for_them(user, eyes):
    tab = user.tab
    place = at(user, "Delete")
    for kind in ("down", "up"):
        tab.input({"kind": kind, **place, "button": "left"})
    assert eyes.until(lambda: tab.dialog)["message"] == "Really?"
    assert "waits for the user" in user.act("click", "Add up")
    tab.answer(True)
    eyes.until(lambda: tab.dialog is None)
    eyes.until(lambda: "gone" in user("read"))


@real
def test_a_slow_panel_gets_the_last_picture_not_all(user, eyes):
    tab = user.tab
    tab.unwatch(eyes)
    waiting = []
    tab.watch("slow", waiting.append, 600, 500, 1)
    eyes.until(lambda: waiting)
    tab._chrome.call("Runtime.evaluate", tab.session, expression="setInterval(() => { document.body.style.paddingTop = Math.random() * 99 + 'px' }, 16)")
    time.sleep(1)
    assert len(waiting) <= 3
    tab.unwatch("slow")


@real
def test_a_page_at_rest_costs_nothing(user, eyes):
    time.sleep(1)
    seen = len(eyes.pictures)
    time.sleep(1)
    assert len(eyes.pictures) <= seen + 1


@real
def test_the_window_watches_through_the_host(window, site):  # noqa: F811
    session_id, url = window.open(), f"http://localhost:{site.server_port}/"
    assert window.listing[0]["browser"] is None
    with pytest.raises(ValueError, match="no page is open"):
        window.ask("browser_watch", session_id=session_id, on=True, width=600, height=500)
    window.ask("browser_go", session_id=session_id, action="open", url=url)
    page = lambda n=0: window.listing[0]["browser"] and window.listing[0]["browser"]["tabs"][n]
    window.until(lambda: (page() or {}).get("url") == url)
    window.ask("browser_watch", session_id=session_id, on=True, width=600, height=500)

    def frames():
        return [m for m in window.messages if m["type"] == "browser_frame"]

    window.until(frames)
    window.send("browser_input", session_id=session_id, kind="seen")
    for nonsense in ({"kind": "down"}, {"kind": "fly"}, {}):
        window.send("browser_input", session_id=session_id, **nonsense)
    window.ask("browser_go", session_id=session_id, action="open", url=url + "next", tab=1)
    count = len(frames())
    window.until(lambda: page()["url"].endswith("/next"))
    window.send("browser_input", session_id=session_id, kind="seen")
    window.until(lambda: len(frames()) > count or len(frames()) > 1)
    window.ask("browser_watch", session_id=session_id, on=False, tab=1)
    window.ask("browser_go", session_id=session_id, action="open", url=url)  # in a tab of its own
    window.until(lambda: len(window.listing[0]["browser"]["tabs"]) == 2 and window.listing[0]["browser"]["front"] == 2)
    window.ask("browser_show", session_id=session_id, tab=1)
    assert base64.b64decode(window.ask("browser_picture", session_id=session_id))[:2] == b"\xff\xd8"
    window.ask("browser_close", session_id=session_id, tab=1)
    window.until(lambda: [t["id"] for t in window.listing[0]["browser"]["tabs"]] == [2])
    window.ask("browser_forget")
    window.until(lambda: window.listing[0]["browser"] is None)


@real
@pytest.mark.parametrize("delay", [0, 0.25])
def test_the_last_change_is_seen_also_by_a_slow_panel(user, eyes, delay):
    """The page turns from red to green while pictures are on their way, then rests."""
    tab, seen = user.tab, []
    tab.unwatch(eyes)

    def look(picture):
        seen.append(picture["data"])
        threading.Timer(delay, tab.seen).start()

    run = lambda code: tab._chrome.call("Runtime.evaluate", tab.session, expression=code)
    run("document.body.innerHTML = ''; document.body.style.background = 'red'")
    tab.watch("slow", look, 300, 300, 1)
    for _ in range(4):
        run("var n = 0; var t = setInterval(() => { document.body.style.background = ++n < 12 ? (n % 2 ? 'blue' : 'red') : 'lime'; if (n >= 12) clearInterval(t) }, 16)")
        time.sleep(1.2)
        colors = _color(tab, seen[-1])
        assert colors[1] > 200 and colors[0] < 60, colors
    tab.unwatch("slow")


def _color(tab, data):
    """Of the pixel in the middle. Chrome itself reads the picture."""
    code = ("new Promise(r => { const i = new Image(); i.onload = () => { const c = document.createElement('canvas'); c.width = c.height = 9;"
            "const x = c.getContext('2d'); x.drawImage(i, 0, 0, 9, 9); r([...x.getImageData(4, 4, 1, 1).data]) }; i.src = 'data:image/jpeg;base64," + data + "' })")
    return tab._chrome.call("Runtime.evaluate", tab.session, expression=code, awaitPromise=True, returnByValue=True)["result"]["value"]


@real
def test_no_more_than_thirty_pictures_a_second(user, eyes):
    user.tab._chrome.call("Runtime.evaluate", user.tab.session, expression=(
        "(function move() { document.body.style.paddingTop = Math.random() * 99 + 'px'; requestAnimationFrame(move) })()"))
    time.sleep(0.5)
    before = len(eyes.pictures)
    time.sleep(2)
    assert 20 < len(eyes.pictures) - before < 70
