"""One page, for a model that reads text and for a user who looks at the same page.

The model sees the accessibility tree: headings, texts, links, buttons and fields, as
a screen reader has them. What it can act on has a ref, `button "Save" [e7]`. A ref
belongs to an element, not to a position, so it stays the same until the page is
left. That makes it cheap to say after an action only what is different now.

What the page may not do:
- lead somewhere the user has not agreed to. Requests for a new document stop here
  first, also each step of a redirect, and only sites in `allowed` go through
- start downloads (only the user
  may, see manager.py), or hold everything up with a dialog

The user sees the same tab in a panel (watch) and can use it (input). Chrome sends a
picture only when something has changed, and the next one only after the last one was
seen, so a slow panel gets fewer pictures instead of a queue of old ones. Where the
user goes, the page may go: the stop for other sites is meant for the model.
"""

import base64
import contextlib
import itertools
import logging
import re
import threading
import time
from collections import deque
from collections.abc import Callable, Iterator
from urllib.parse import quote, quote_plus

from ..webpage import host_of, is_local
from . import project
from .chrome import SIZE, BrowserError, Chrome

MAX_LINES = 4000  # of a page. Long before that the text limit of the tool ends it
MAX_CONSOLE = 200
MAX_STALE = 256
BY_USER = 2.0  # seconds after a click or a key of the user in which a new page counts as their wish
MAX_HEIGHT = 5000  # of a page in the panel: one as wide as a desktop is made much smaller in a narrow panel, and has to fill it
PACE = 0.033  # seconds between two pictures. 60 a second would cost twice the work
STILL = 1.2  # seconds without new text, after which a page of the web counts as finished, whatever it still loads
EMPTY = 10  # seconds to wait for a page that shows nothing yet
QUIET = 0.35  # seconds without a request, after which a page counts as finished
ACTIONS = ("click", "type", "press", "select", "hover", "scroll", "back", "forward", "reload", "wait", "resize", "upload")
NEEDS_REF = ("click", "type", "select", "hover", "upload")
NEEDS_TEXT = ("type", "press", "select", "wait", "resize", "upload")
LONGEST_PAUSE = 30  # seconds
WAIT = 20.0  # seconds, the longest that wait waits
# width, height, pixels per point, touch. Common sizes, not those of one device
DEVICES = {"mobile": (390, 844, 3.0, True), "tablet": (820, 1180, 2.0, True)}

# why a page could not be opened, for a model that would otherwise try again and again
_FAILURES = (
    (r"NAME_NOT_RESOLVED|NAME_RESOLUTION", "there is no such address: the name of the site was not found. Check how it is spelled"),
    (r"CONNECTION_REFUSED|CONNECTION_RESET|CONNECTION_CLOSED|EMPTY_RESPONSE|ADDRESS_UNREACHABLE",
     "nothing answers at this address"),
    (r"CERT_|SSL_", "the site's certificate is not valid, so the browser does not trust it. Do not try to get around this: tell the user"),
    (r"INTERNET_DISCONNECTED|TIMED_OUT|NETWORK_CHANGED|PROXY|TUNNEL|NETWORK_ACCESS_DENIED",
     "the network does not reach it: this computer may be offline, or behind a proxy. Tell the user; trying again will not help"),
    (r"BLOCKED_BY", "the browser was not allowed to load it"),
    (r"UNSAFE_PORT", "browsers do not open this port, for safety. The server has to use another one"),
    (r"TOO_MANY_REDIRECTS", "the site sends the browser round in circles (too many redirects). Often it wants a login: hand over to the user"),
)
_STATUS = {
    401: "the site wants a login", 403: "the site refuses access. It may want a login, or not let automated browsers in",
    404: "there is no such page on this site", 429: "the site has been asked too often. Wait a while before you try again",
    451: "the site is not available in this country",
}
# a page that only a person can get through
_PERSON = re.compile(r"captcha|recaptcha|hcaptcha|challenge|verif|human|robot|验证|人机|安全检查|sign[\s_-]?in|log[\s_-]?in|登录|登入", re.IGNORECASE)
HAND_OVER = ("If the user has told you the account and password for this site, type them in. If not, ask them for it, "
             "or let them do it: browser_act action=handoff with what they should do. A captcha or a check that you are a person "
             "is always for the user. Do not try again unasked.")

_ACTIVE = frozenset({
    "button", "link", "textbox", "searchbox", "checkbox", "radio", "combobox", "listbox", "option", "menuitem", "menuitemcheckbox",
    "menuitemradio", "tab", "switch", "slider", "spinbutton", "treeitem", "DateTime", "Date", "ColorWell", "DisclosureTriangle",
})
_SILENT = frozenset({"generic", "none", "InlineTextBox", "RootWebArea", "LineBreak", "ListMarker", "presentation", "paragraph", "LabelText",
                     "Section", "strong", "emphasis", "rowgroup", "LayoutTable", "LayoutTableRow", "LayoutTableCell"})
_KEYS = {
    "enter": ("Enter", 13, "\r"), "tab": ("Tab", 9, ""), "escape": ("Escape", 27, ""), "backspace": ("Backspace", 8, ""), "delete": ("Delete", 46, ""),
    "arrowup": ("ArrowUp", 38, ""), "arrowdown": ("ArrowDown", 40, ""), "arrowleft": ("ArrowLeft", 37, ""), "arrowright": ("ArrowRight", 39, ""),
    "home": ("Home", 36, ""), "end": ("End", 35, ""), "pageup": ("PageUp", 33, ""), "pagedown": ("PageDown", 34, ""), "space": (" ", 32, " "),
}
_MODIFIERS = {"alt": 1, "control": 2, "ctrl": 2, "meta": 4, "cmd": 4, "shift": 8}

# sent as editing commands too, so they do not depend on the key bindings of the platform
_EDITING = {"a": "selectAll", "z": "undo", "y": "redo", "x": "cut"}
# the list of a <select> is a window of the system. The panel draws it instead
_LIST_AT = """(() => {
  const list = document.elementFromPoint(%f, %f)?.closest("select");
  if (!list || list.multiple || list.size > 1 || list.disabled) return null;
  list.focus();
  window.__pocket_harnessList = list;
  const box = list.getBoundingClientRect();
  return {x: box.left, y: box.bottom, width: box.width, index: list.selectedIndex,
    options: [...list.options].slice(0, 1000).map((o) => ({label: o.label, disabled: o.disabled || !!o.parentElement.disabled}))};
})()"""
_CHOOSE = """(() => {
  const list = window.__pocket_harnessList, index = %d;
  if (!list?.isConnected || index < 0 || index >= list.options.length || index === list.selectedIndex) return;
  list.selectedIndex = index;
  for (const type of ["input", "change"]) list.dispatchEvent(new Event(type, {bubbles: true}));
})()"""

# short: on a website it is text by strangers, in a message of the user
_PICK = """(() => {
  const e = document.elementFromPoint(%f, %f);
  if (!e) return null;
  const cut = (text, n) => text.replace(/\\s+/g, " ").trim().slice(0, n), box = e.getBoundingClientRect(), style = getComputedStyle(e);
  const step = (n) => {
    if (n.id) return "#" + CSS.escape(n.id);
    const same = [...(n.parentElement?.children ?? [])].filter((s) => s.tagName === n.tagName);
    return n.tagName.toLowerCase() + (same.length > 1 ? `:nth-of-type(${same.indexOf(n) + 1})` : "");
  };
  const path = [];
  for (let n = e; n && n.tagName !== "HTML" && path.length < 6; n = n.parentElement) { path.unshift(step(n)); if (n.id) break; }
  return {
    selector: path.join(" > ") || "html", text: cut(e.innerText || e.getAttribute("aria-label") || e.getAttribute("alt") || e.getAttribute("placeholder") || "", 80),
    tag: cut(e.tagName.toLowerCase() + [...e.classList].slice(0, 4).map((c) => "." + c).join(""), 120),
    look: `${Math.round(box.width)}×${Math.round(box.height)}px, ${style.fontSize}, ${style.color}`,
    x: box.left, y: box.top, width: box.width, height: box.height,
  };
})()"""

# runs on the element: is it visible, and what would a click in its middle hit?
_AIM = """function () {
  this.scrollIntoView({block: "center", inline: "center", behavior: "instant"});
  const boxes = [...this.getClientRects()].filter((r) => r.width > 0 && r.height > 0);
  if (!boxes.length || !this.checkVisibility({visibilityProperty: true})) return {problem: "it is not visible"};
  if (this.matches(":disabled")) return {problem: "it is disabled"};
  const box = boxes[0], x = box.left + box.width / 2, y = box.top + box.height / 2;
  const hit = this.getRootNode().elementFromPoint(x, y);
  if (hit && hit !== this && !this.contains(hit) && !hit.contains(this) && ![...(this.labels ?? [])].some((l) => l.contains(hit))) {
    const name = hit.tagName.toLowerCase() + (hit.id ? "#" + hit.id : "");
    return {problem: "it is covered by <" + name + "> " + JSON.stringify((hit.innerText ?? "").trim().slice(0, 60))};
  }
  return {x, y};
}"""
_FIELD = """function () {
  const tag = this.tagName.toLowerCase();
  return {type: tag === "input" ? this.type : tag, editable: this.isContentEditable || tag === "textarea" ||
    (tag === "input" && !["button", "submit", "reset", "checkbox", "radio", "file", "image", "range", "color"].includes(this.type)), readonly: !!this.readOnly};
}"""
_CLEAR = """function () {
  this.focus();
  if (this.select) this.select(); else getSelection().selectAllChildren(this);
}"""
_SET = """function (value) { // date, time and the like: typing depends on the language of the system
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set.call(this, value);
  for (const type of ["input", "change"]) this.dispatchEvent(new Event(type, {bubbles: true}));
  return this.value;
}"""
_SELECT = """function (wanted) {
  if (this.tagName !== "SELECT") return {problem: "it is not a <select>; click it and then the option"};
  const name = (o) => o.label.trim(), options = [...this.options];
  const found = options.find((o) => name(o) === wanted || o.value === wanted) ?? options.find((o) => name(o).includes(wanted));
  if (!found) return {problem: "there is no such option. There are: " + options.slice(0, 50).map(name).join(" | ")};
  this.value = found.value;
  for (const type of ["input", "change"]) this.dispatchEvent(new Event(type, {bubbles: true}));
  return {};
}"""


def _why(problem: str, local: bool) -> str:
    for pattern, said in _FAILURES:
        if re.search(pattern, problem):
            if local and "nothing answers" in said:
                return said + ". Is the server running, and outside of the sandbox? preview_server starts one"
            return said + "."
    return "the browser could not load it." + (" Is the server running, and outside of the sandbox?" if local else "")


_ASKS = """(() => {
  const seen = (e) => e.offsetParent !== null || e.getClientRects().length > 0;
  return [...document.querySelectorAll('input[type=password],input[type=email],input[autocomplete=one-time-code],#challenge-running,.cf-turnstile')].some(seen)
    || [...document.querySelectorAll('iframe')].some((f) => seen(f) && /captcha|challenge|turnstile|verify/i.test(f.src));
})()"""


class Tab:
    """Every method that is not marked as an event may be called from one
    thread at a time: `lock`."""

    def __init__(self, chrome: Chrome, target: str, session: str, on_change: Callable[[], None] = lambda: None,
                 refs: Iterator[int] | None = None, on_window: Callable[..., None] | None = None):
        """refs: the numbers for refs, shared by the tabs of a conversation.
        on_window(target, session, user): adopt a popup. On a thread of its own."""
        self._chrome = chrome
        self.target, self.session = target, session
        self.number = 0  # in its conversation, see manager.py
        self.background = False
        self.by_model = False  # it was opened by the model, and the user has not put another page there
        self.lock = threading.RLock()
        self.url = "about:blank"
        self.allowed: set[str] = set()
        self.anywhere = False  # full mode
        self.crashed = self.failed = False  # failed: there is only an error of the browser
        self.status = 0  # HTTP status of the page
        self._device: tuple[int, int, float, bool] | None = None  # a size the model has chosen, see resize
        self._panel = (SIZE[0], SIZE[1], 1.0)  # what the panel wants
        self._frames: dict[str, str] = {}  # target of a frame in a process of its own -> its session
        self._refs: dict[str, tuple[str, int]] = {}  # ref -> session, node
        self._nodes: dict[tuple[str, int], str] = {}
        self._labels: dict[str, str] = {}
        self._positions = {}
        self.confirm = None
        self._identity = {}
        self._live = {}
        self._errors = deque(maxlen=32)
        self._sequence = 0
        self._repeat = (None, 0)
        self._document = 0
        self.context = "local"
        self.manual = False
        self._numbers = refs or itertools.count(1)  # never used again, so an old ref cannot mean something new
        self._before: list[str] = []  # the page as the model knows it
        self._console: deque[dict] = deque(maxlen=MAX_CONSOLE)
        self._requests: dict[str, str] = {}  # running: ID -> address
        self._loading = False
        self._last = 0.0  # when something happened to the requests
        self._notes: list[str] = []  # what the model has to hear with the next result
        self._accept = False  # dialogs
        self._open_window = on_window
        self._changed = on_change  # the address, the title, loading, a dialog
        self.title = ""
        self.dialog: dict | None = None  # one that the user has to answer
        self._viewers: dict[object, Callable[[dict], None]] = {}
        self.files: Callable[[], str | None] = lambda: None  # the folder whose files are pages here, see project.py
        self._of_project = False  # the page is one of them
        self._large: dict[str, str] = {}  # file:// address of a PDF that Chrome opens itself -> what we call it
        self._size = SIZE
        self._next_at = 0.0
        self._in_look_until = 0.0
        self._count, self._restless, self._looking = 0, False, False  # see _last_look()
        self._framed, self._shown, self._looked, self._pointed = "", "", "", 0  # the last picture: from Chrome, for the viewers, by looking
        self._unseen: deque[int] = deque()  # pictures that nobody has said to have seen. Chrome sends up to two ahead
        self._pointer = [0.0, 0.0, 0]  # where the model has clicked, and how often
        self._user_until = 0.0
        self._used_at = -100.0  # when the user has done something here
        self._acting, self._acted_at = False, -100.0  # the model, see model_acts()
        self._secrets: set[str] = set()  # passwords filled in here, which no result may contain
        self._prepare(session)
        chrome.post("Page.setLifecycleEventsEnabled", session, enabled=True)
        if not chrome.window:
            chrome.post("Emulation.setFocusEmulationEnabled", session, enabled=True)

    def _prepare(self, session: str) -> None:
        """For the page, and for frames in a process of their own. Nobody waits for an answer."""
        for domain in ("Page", "Runtime", "Log", "Network", "DOM", "Accessibility"):
            self._chrome.post(f"{domain}.enable", session)
        if not self._chrome.window:
            self._chrome.post("Network.setUserAgentOverride", session, userAgent=self._chrome.ua)
        self._chrome.post("Fetch.enable", session, patterns=[{"resourceType": "Document", "requestStage": "Request"},
                                                             {"urlPattern": f"{project.ORIGIN}*", "requestStage": "Request"}])
        # popups and frames stop before they run, until we have looked at them
        self._chrome.post("Target.setAutoAttach", session, autoAttach=True, waitForDebuggerOnStart=True, flatten=True, filter=[{"type": "iframe"}])

    # -- events, on the thread that reads ----------------------------------------------

    def owns(self, session: str | None) -> bool:
        return session == self.session or session in self._frames.values()

    def owns_frame(self, frame: str | None) -> bool:
        """A frame of the page that has a process of its own."""
        return frame in self._frames

    def model_acts(self) -> bool:
        """What happens now comes of what the model does: it acts, or has just done so."""
        user = self._user_until - BY_USER  # when the user last clicked or typed in the panel
        return self._acting or (time.monotonic() < self._acted_at + BY_USER and self._acted_at > user)

    def asks_for_person(self) -> bool:
        """The page wants a login or a check that only a person does: a password field, a captcha. For the
        hand-over, which ends by itself once that is gone. True while it cannot be known."""
        if self._loading or self.dialog is not None:
            return True
        try:
            found = self._chrome.call("Runtime.evaluate", self.session, timeout=3, returnByValue=True, expression=_ASKS)["result"].get("value")
        except BrowserError:
            return True
        return bool(found) or self.challenge() or (not is_local(host_of(self.url)) and bool(_PERSON.search(f"{self.url} {self.title}")))

    def note(self, text: str) -> None:
        """For the model, with the next result."""
        self._notes.append(text)

    def happened(self, method: str, p: dict, session: str) -> None:
        handler = getattr(self, "_on_" + method.replace(".", "_"), None)
        if handler is not None:
            handler(p, session)

    def _may_go(self, url: str) -> bool:
        if not url.startswith(("http://", "https://")):
            return url == "about:blank" or url in self._large
        host = host_of(url)
        if self.context == "profile" and is_local(host):
            return False
        if time.monotonic() < self._user_until and host:
            self._user_until = time.monotonic() + BY_USER  # a sign-in goes through several addresses
            self.allowed.add(host)
        return self.anywhere or host in self.allowed or (is_local(host) and any(map(is_local, self.allowed)))

    def _on_Fetch_requestPaused(self, p: dict, session: str) -> None:
        url = p["request"]["url"]
        main = p["frameId"] == self.target and p.get("resourceType") == "Document"  # the main frame has the ID of its target
        if not main or self._may_go(url):
            mine = host_of(url) == project.HOST
            if main:
                self._of_project = mine
            if not mine:
                self._chrome.post("Fetch.continueRequest", session, requestId=p["requestId"])
            elif self._of_project and session == self.session and self.context == "local":
                # beside this thread, which all events of Chrome come through
                threading.Thread(target=self._serve, args=(p, session), daemon=True).start()
            else:  # another site has no business there
                self._chrome.post("Fetch.failRequest", session, requestId=p["requestId"], errorReason="AccessDenied")
            return
        self._chrome.post("Fetch.failRequest", session, requestId=p["requestId"], errorReason="Aborted")
        self._notes.append(f"The page wanted to go to another site, which was not opened: {url[:500]}\n"
                           "Call browser_open with that address if you need it.")

    def _to_open(self, url: str) -> str:
        """The address for Chrome: another one for a large PDF of the project."""
        if host_of(url) == project.HOST and (file := project.too_large(self.files(), url)) is not None:
            self._large[file.as_uri()] = url
            return file.as_uri()
        return url

    def _serve(self, p: dict, session: str) -> None:
        asked = {name.lower(): value for name, value in p["request"].get("headers", {}).items()}
        status, headers, body = project.answer(self.files(), p["request"]["url"], asked.get("range"))
        with contextlib.suppress(BrowserError):  # the page is gone
            self._chrome.post("Fetch.fulfillRequest", session, requestId=p["requestId"], responseCode=status,
                              responseHeaders=[{"name": n, "value": v} for n, v in headers.items()], body=base64.b64encode(body).decode())

    def _on_Target_attachedToTarget(self, p: dict, session: str) -> None:
        info, child = p["targetInfo"], p["sessionId"]
        if info["type"] == "iframe":
            self._frames[info["targetId"]] = child
            self._prepare(child)
        elif info["type"] == "page" and self._open_window:
            threading.Thread(target=self._open_window, args=(info["targetId"], child, time.monotonic() < self._user_until),
                             daemon=True).start()
            return
        self._chrome.post("Runtime.runIfWaitingForDebugger", child)

    def _on_Target_detachedFromTarget(self, p: dict, session: str) -> None:
        self._frames = {target: s for target, s in self._frames.items() if s != p["sessionId"]}

    def challenge(self):
        return bool(re.search(r"just a moment|checking your browser|captcha|人机验证|安全验证", self.title, re.IGNORECASE)
                    or any("verify you are human" in line.lower() for line in self._before[:20]))

    def _on_Page_frameNavigated(self, p: dict, session: str) -> None:
        if session != self.session or p["frame"].get("parentId"):
            return
        self.url = p["frame"].get("unreachableUrl") or p["frame"]["url"]
        self.url = self._large.get(self.url, self.url)
        self.failed = "unreachableUrl" in p["frame"]
        self._of_project = host_of(self.url) == project.HOST
        self._refs, self._nodes, self._labels, self._before = {}, {}, {}, []
        self._document += 1
        self._positions.clear()
        self._identity.clear()
        self._live.clear()
        self._requests.clear()
        self.title = ""
        self._changed()

    def _on_Runtime_executionContextsCleared(self, p: dict, session: str) -> None:
        # not in frameNavigated, which may come after the first messages of the new page:
        # this one is from the same source as they are, so it stands before them
        if session == self.session:
            self._console.clear()

    def _on_Page_navigatedWithinDocument(self, p: dict, session: str) -> None:
        if p["frameId"] == self.target:
            self.url = p["url"]
            self._changed()

    def _on_Page_javascriptDialogOpening(self, p: dict, session: str) -> None:
        if self._viewers and time.monotonic() < self._user_until and p["type"] != "beforeunload":
            self.dialog = {"type": p["type"], "message": p["message"][:2000], "default": p.get("defaultPrompt", "")}
            self._changed()
            return
        accept = p["type"] in ("alert", "beforeunload") or self._accept and self._acting
        self._accept = False
        self._chrome.post("Page.handleJavaScriptDialog", session, accept=accept, promptText=p.get("defaultPrompt", ""))
        if p["type"] != "beforeunload":
            self._notes.append(f"A dialog ({p['type']}) said: {p['message'][:500]!r}. It was " + (
                "closed." if p["type"] == "alert" else "accepted." if accept else
                "dismissed. Use handoff for manual confirmation."))

    def _on_Page_frameStartedLoading(self, p: dict, session: str) -> None:
        if p["frameId"] == self.target:
            self._loading, self._last = True, time.monotonic()
            self._changed()

    def _on_Page_frameStoppedLoading(self, p: dict, session: str) -> None:
        if p["frameId"] == self.target:
            self._loading, self._last = False, time.monotonic()
            self._changed()
            threading.Thread(target=self._ask_title, daemon=True).start()  # not here: this thread reads the answers

    def _on_Network_requestWillBeSent(self, p: dict, session: str) -> None:
        if p.get("type") in ("Document", "XHR", "Fetch", "Script", "Stylesheet"):  # not what stays open, or is only looks
            self._requests[p["requestId"]] = p["request"]["url"]
            self._last = time.monotonic()

    def _on_Network_responseReceived(self, p: dict, session: str) -> None:
        if p.get("type") == "Document" and p.get("frameId") == self.target and session == self.session:
            self.status = p["response"]["status"]
        if p["response"]["status"] >= 400 and not p["response"]["url"].endswith("/favicon.ico"):  # asked for by Chrome, not by the page
            self._log("error", f"{p['response']['status']} {p['response'].get('statusText', '')} {p['response']['url'][:300]}", "network")
        if "event-stream" in p["response"].get("mimeType", ""):
            self._requests.pop(p["requestId"], None)

    def _on_Network_loadingFinished(self, p: dict, session: str) -> None:
        if self._requests.pop(p["requestId"], None) is not None:
            self._last = time.monotonic()

    def _on_Network_loadingFailed(self, p: dict, session: str) -> None:
        url = self._requests.pop(p["requestId"], None)
        self._last = time.monotonic()
        if url and not p.get("canceled") and p.get("errorText") != "net::ERR_ABORTED":
            self._log("error", f"{p.get('errorText')} {url[:300]}", "network")

    def _on_Runtime_consoleAPICalled(self, p: dict, session: str) -> None:
        said = " ".join(str(a["value"]) if "value" in a else a.get("description", a["type"]) for a in p["args"])
        self._log({"error": "error", "assert": "error", "warning": "warning"}.get(p["type"], "info"), said, "console", p.get("stackTrace"))

    def _on_Runtime_exceptionThrown(self, p: dict, session: str) -> None:
        d = p["exceptionDetails"]
        self._log("error", (d.get("exception") or {}).get("description") or d["text"], "exception")

    def _on_Log_entryAdded(self, p: dict, session: str) -> None:
        if p["entry"]["source"] != "network":  # we have those already
            self._log(p["entry"]["level"], p["entry"]["text"], p["entry"]["source"])

    def _on_Inspector_targetCrashed(self, p: dict, session: str) -> None:
        self.crashed = True
        self._changed()

    def _on_Page_javascriptDialogClosed(self, p: dict, session: str) -> None:
        if self.dialog is not None:
            self.dialog = None
            self._changed()

    def _on_Page_screencastFrame(self, p: dict, session: str) -> None:
        if session != self.session:
            return
        self._unseen.append(p["sessionId"])
        size = p["metadata"]
        pointer_moved = self._pointer[2] != self._pointed
        if time.monotonic() < self._in_look_until and not pointer_moved:
            self._framed = p["data"]
            self.seen()
            return
        fresh = p["data"] != self._framed or pointer_moved
        self._framed, self._pointed = p["data"], self._pointer[2]
        if fresh:
            self._count += 1
            self._restless = True
            # On Windows HiDPI (--headless=new with deviceScaleFactor > 1), Chrome's
            # screencast metadata reports physical pixels (width * scale) rather than CSS px.
            width, height = self._size if self._size[0] and self._size[1] else (size["deviceWidth"], size["deviceHeight"])
            self._show(p["data"], width, height)
        if not fresh or not self._viewers:
            self.seen()  # taking a picture in _last_look() makes Chrome send the same one again

    def _show(self, data: str, width: float, height: float) -> None:
        self._shown = data
        for show in list(self._viewers.values()):
            show({"data": data, "width": width, "height": height, "pointer": list(self._pointer)})

    def _log(self, level: str, text: str, source: str, stack: dict | None = None) -> None:
        place = next((f" ({f['url'].rsplit('/', 1)[-1]}:{f['lineNumber'] + 1})" for f in (stack or {}).get("callFrames", []) if f["url"]), "")
        self._sequence += 1
        self._console.append({"level": level, "text": text[:1000] + place, "source": source})
        if level == "error":
            self._errors.append((self._sequence, source, (text[:300] + place)[:400]))

    # -- what the tools ask for -----------------------------------------------------------

    def open(self, url: str, anywhere: bool = False, wait: float = 0) -> dict:
        host = host_of(url)
        if host is None:
            raise BrowserError("the address must begin with http:// or https://")
        with self.lock:
            self.anywhere = anywhere
            # the same site for everybody but a computer
            self.allowed |= {host, host.removeprefix("www."), f"www.{host}"}
            self._notes.clear()
            self._loading = True
            self._last = time.monotonic()
            self.status = 0
            cursor = self._sequence
            self._acting = True
            try:
                problem = self._chrome.call("Page.navigate", self.session, timeout=30, url=self._to_open(url)).get("errorText")
                # with a note, that says it: another site, a download
                if problem and not self._notes and not (problem == "net::ERR_HTTP_RESPONSE_CODE_FAILURE" and self.status):
                    raise BrowserError(f"{url} could not be opened ({problem}): {_why(problem, is_local(host))}")
                self._settle(3 if self.background else 15, opened=url)
                self._pause(wait)
            finally:
                self._acting, self._acted_at = False, time.monotonic()
            lines = self._read()
            self._judge(lines)
            result = self._result(lines)
            if is_local(host_of(self.url)):  # what the model works on: it would ask for the console next
                result["errors"] = self._hide(list(dict.fromkeys(f"{source}: {msg}" for seq, source, msg in list(self._errors) if seq > cursor))[:6])
            return result

    def _judge(self, lines: list[str]) -> None:
        """A note on what is wrong with a page that has come, so that the model does not take an error page for
        the site, nor try what only a person can do."""
        if self.status >= 400:
            said = _STATUS.get(self.status) or ("the site has an error of its own" if self.status >= 500 else "the site says no")
            self._notes.append(f"The site answered HTTP {self.status}: {said}." + (f" {HAND_OVER}" if self.status in (401, 403) else ""))
        elif is_local(host_of(self.url)):
            return  # the user's own project: a login form there is something to test
        elif _PERSON.search(f"{self.url} {self.title}") or (len(lines) < 40 and any(_PERSON.search(line) for line in lines[:40] if "textbox" not in line)):
            self._notes.append(f"This page may want a login or a check by a person. {HAND_OVER}")

    @property
    def snapshot(self):
        return f"{self.number}.{self._document}.{hash(tuple(self._before)) & 0xffffffff:x}"

    def read(self, mode="compact", ref=None) -> dict:
        with self.lock:
            if mode not in ("compact", "full"):
                raise BrowserError("expected compact or full")
            lines = self._read(mode == "full")
            if ref:
                target = self._resolve(ref)
                i = self._positions[target]
                indent = len(lines[i]) - len(lines[i].lstrip())
                end = next((j for j in range(i+1, len(lines)) if not lines[j].startswith(" "*(indent+1))), len(lines))
                lines = [line[indent:] for line in lines[i:end]]
            return self._result(lines)

    def _resolve(self, ref):
        old = self._identity.get(ref)
        if ref in self._live and old == self._live[ref]:
            return ref
        matches = [r for r, key in self._live.items() if old and key[-1] and key[-2:] == old[-2:]]
        if len(matches) == 1 and ref not in self._live and self._live[matches[0]] == old and not self._truncated:
            return matches[0]
        i = min(len(self._before)-1, self._positions.get(matches[0] if matches else ref, 0))
        nearby = self._hide(self._before[max(0, i-2):i+5])
        code = "ambiguous_ref" if len(matches) > 1 else "stale_ref"
        raise BrowserError(f"{code}: there is no {ref} safely usable here. {self.snapshot} {str(nearby)[:900]}")

    def act(self, action, ref=None, text=None, host=None, submit=False, snapshot_id=None, wait_for=None, timeout_ms=5000, wait: float = 0):
        if submit and action != "type":
            raise BrowserError("submit requires type")
        if action not in ACTIONS or action in NEEDS_REF and not ref:
            raise BrowserError(f"{action} needs the ref of an element or is unknown")
        if action in NEEDS_TEXT and not isinstance(text, str) and not (action == "wait" and wait_for):
            raise BrowserError(f"{action} needs text")
        if wait_for is not None:
            keys = set(wait_for) if isinstance(wait_for, dict) else set()
            if not (keys in ({"text"}, {"network_idle"}, {"url_changed"})
                    or keys == {"ref", "state"} and wait_for["state"] in ("visible", "hidden")):
                raise BrowserError("expected one wait_for condition")
            if not 1 <= timeout_ms <= 30000 or not all(wait_for.values()):
                raise BrowserError("invalid timeout or condition")
        with self.lock:
            if self.dialog:
                raise BrowserError("the page waits for the user to answer a dialog")
            if host and host_of(self.url) != host:
                raise BrowserError("the page has changed; read it first")
            if snapshot_id and snapshot_id != self.snapshot:
                raise BrowserError("stale_snapshot: read the page again")
            start, url = time.monotonic(), self.url
            original = ref
            # A pure wait can compare against the last observation. Actions still validate live refs.
            before = self._before if action == "wait" and not ref else self._read()
            if ref:
                ref = self._resolve(ref)
            if snapshot_id and not ref and snapshot_id != self.snapshot:
                raise BrowserError("stale_snapshot: read the page again")
            key = (url, self.snapshot, action, ref, hash(text), submit)
            previous, count = self._repeat
            if key == previous and count >= 2:
                raise BrowserError("no_effect_detected: read the page or try a different action")
            label = self._labels.get(ref, "")
            activate = action == "click" or action == "press" and text.lower().split("+")[-1] in ("enter", "space", " ")
            risky = activate and re.search(
                r"\b(pay|purchase|buy|place order|checkout|delete|remove|send|submit|publish|transfer)\b|支付|付款|购买|下单|删除|发送|提交|发布|转账",
                label, re.IGNORECASE)
            external = not is_local(host_of(url))
            approved = risky or external and (submit or action == "upload" or activate and self._submits(ref))
            if approved:
                if not self.confirm:
                    raise BrowserError("awaiting_approval: human confirmation required")
                stamp = self.snapshot
                self.confirm(f"{host_of(url)} · {action} {label[:120]}")
                self._read()
                if url != self.url or stamp != self.snapshot or ref and ref not in self._live:
                    raise BrowserError("page changed during approval")
            if self.manual:
                raise BrowserError("user in control")
            self._accept = bool(approved)
            cursor = self._sequence
            self._notes.clear()
            self._acting = True
            now = None
            try:
                if action != "wait" or not wait_for:
                    getattr(self, "_do_" + action)(ref, text)
                if submit:
                    self._press("Enter")
                if wait_for:
                    now = self._wait_for(wait_for, timeout_ms, url, after_action=action != "wait")
                else:
                    self._settle(6)
                if wait:
                    self._pause(wait)
                    now = None
            finally:
                self._acting, self._acted_at = False, time.monotonic()
                self._accept = False
            if now is None:
                now = self._read()
            self._judge(now)
            known = set(before) if url == self.url else set()
            new = [line for line in now if line not in known]
            changes = {}
            for i, line in enumerate(now):
                role = line.strip().partition(" ")[0]
                if role in ("alert", "status", "dialog") and any(item not in known for item in now[i:i+2]):
                    changes["dialog" if role == "dialog" else "toast"] = " ".join(now[i:i+2])[:160]
            if url != self.url:
                changes["url_changed"] = True
            if gone := len(known - set(now)):
                changes["removed"] = gone
            errors = list(dict.fromkeys(f"{source}: {msg}" for seq, source, msg in list(self._errors) if seq > cursor))
            changed = now != before or url != self.url or bool(self._notes)
            count = count+1 if key == previous else 1
            self._repeat = (key, count) if not changed and action in ("click", "press", "type", "select") else (None, 0)
            logging.getLogger(__name__).info("browser.step", extra={"browser": {
                "tab": self.number, "action": action, "ref": original, "relocated": ref != original,
                "changed": changed, "elapsed_ms": round((time.monotonic()-start)*1000)}})
            return self._hide(dict(self._result(now), new=new, changes=changes, **({"errors": errors[:6]} if errors else {})))

    def _submits(self, ref):
        test = "function(){return !!this.form && (this.type==='submit'||this.type==='image')}"
        return not ref or self._on(ref, test)

    def _wait_for(self, condition, timeout, url, *, after_action=False):
        started = time.monotonic()
        end = started + timeout/1000
        while not self.manual:
            if "ref" in condition:
                self._read()
                ref = condition["ref"]
                if ref not in self._identity:
                    raise BrowserError("unknown wait ref")
                ready = (ref in self._live) == (condition["state"] == "visible")
            elif "text" in condition:
                ready = any(condition["text"] in line for line in self._read())
            elif "network_idle" in condition:
                # Chrome may acknowledge the click before reporting the fetch
                # it triggered. Pre-click idle time cannot satisfy this wait.
                last = max(started, self._last) if after_action else self._last
                ready = not self._loading and not self._requests and time.monotonic() - last >= QUIET
            else:
                ready = self.url != url
            if ready:
                return self._before if "text" in condition or "ref" in condition else None
            if time.monotonic() >= end:
                raise BrowserError("wait_timeout")
            time.sleep(0.08)
        raise BrowserError("user in control")

    def check(self) -> dict:
        """After a change of the code: load the page again, and say what goes wrong now."""
        with self.lock:
            if not is_local(host_of(self.url)):
                return {"url": self.url, "entries": None}  # no work of ours
            # not under the hands of the user
            if time.monotonic() > self._used_at + 10 and self.dialog is None:
                self._notes.clear()
                for _ in range(5):
                    self._loading, self._last = True, time.monotonic()
                    # a change within a second is none for the cache
                    self._chrome.call("Page.reload", self.session, ignoreCache=True)
                    self._settle(10)
                    if not self.failed:
                        break
                    time.sleep(1)  # many servers start again after a change
                else:
                    raise BrowserError("it does not answer. See the log of the server")
            return self.console()

    def screenshot(self, full: bool = False) -> dict:
        with self.lock:
            params: dict = {"format": "jpeg", "quality": 75}
            if full:
                size = self._chrome.call("Page.getLayoutMetrics", self.session)["cssContentSize"]
                # more than this is neither readable nor accepted by the services
                params |= {"captureBeyondViewport": True, "clip": {"x": 0, "y": 0, "width": min(size["width"], 2000), "height": min(size["height"], 4000), "scale": 1}}
            data = self._chrome.call("Page.captureScreenshot", self.session, timeout=30, **params)["data"]
            base64.b64decode(data, validate=True)
            return {**self._result([]), "lines": None, "jpeg": data}

    def picture(self, x: float = 0, y: float = 0, width: float = 0, height: float = 0) -> str:
        """What the user sees, or a part of it, as a JPEG in base64. For the user: it takes no notes
        away from the model."""
        params: dict = {"format": "jpeg", "quality": 80}
        if width > 0 and height > 0:
            view = self._chrome.call("Page.getLayoutMetrics", self.session)["cssVisualViewport"]
            left, top = max(0.0, x), max(0.0, y)
            right, bottom = min(x + width, view["clientWidth"]), min(y + height, view["clientHeight"])
            if right - left < 1 or bottom - top < 1:
                raise BrowserError("this is not in sight")
            # Chrome wants to know where it is in the whole page
            params["clip"] = {"x": view["pageX"] + left, "y": view["pageY"] + top, "width": right - left, "height": bottom - top, "scale": 1}
        return self._chrome.call("Page.captureScreenshot", self.session, timeout=30, **params)["data"]

    def console(self) -> dict:
        return self._hide({"url": self.url, "entries": list(self._console)})

    # -- what the user does in the panel ------------------------------------------------------

    def state(self) -> dict:
        return {"url": "" if self.url == "about:blank" else self.url, "title": self.title, "loading": self._loading,
                "crashed": self.crashed, "dialog": self.dialog}

    def watch(self, viewer: object, show: Callable[[dict], None], width: int, height: int, scale: float) -> None:
        """show(picture) is called by the thread that reads."""
        width, height, scale = max(200, min(int(width), 2560)), max(200, min(int(height), MAX_HEIGHT)), max(1.0, min(float(scale), 2.0))
        self._viewers[viewer] = show
        self._framed = self._shown = self._looked = ""  # whoever is new has seen nothing yet
        self._unseen.clear()
        self._panel = (width, height, scale)
        self._chrome.call("Emulation.setFocusEmulationEnabled", self.session, enabled=True)
        self._emulate()

    def _emulate(self) -> None:
        """The size of the page: the one the model has chosen, or that of the panel. And pictures of it."""
        width, height, scale, touch = self._device or (*self._panel, False)
        self._size = (width, height)
        self._chrome.call("Emulation.setDeviceMetricsOverride", self.session, width=width, height=height, deviceScaleFactor=scale, mobile=touch)
        self._chrome.call("Emulation.setTouchEmulationEnabled", self.session, enabled=touch)
        if self._viewers:
            self._chrome.call("Page.stopScreencast", self.session)
            shown = min(scale, self._panel[2]) if self._device else scale  # a phone needs no more points than the panel has
            self._chrome.call("Page.startScreencast", self.session, format="jpeg", quality=70,
                              maxWidth=int(width * shown), maxHeight=int(height * shown))
            # Static pages may paint before the first screencast frame arrives.
            self._look_soon()

    def unwatch(self, viewer: object) -> None:
        if self._viewers.pop(viewer, None) is None or self._viewers:
            return
        if self.dialog is not None:
            self.answer(False)  # nobody can do it any more
        self._chrome.call("Page.stopScreencast", self.session)
        self._unseen.clear()
        self._framed = self._shown = self._looked = ""
        self._restless = False

    def seen(self) -> None:
        if not self._unseen:
            return
        number, now = self._unseen.popleft(), time.monotonic()
        # one pace for all of them, or two on their way would make twice as many. Not
        # everyNthFrame: that can leave out the last one before a page comes to rest
        self._next_at = max(now, self._next_at + PACE)
        timer = threading.Timer(self._next_at - now, self._next, (number,))
        timer.daemon = True
        timer.start()

    def _next(self, number: int) -> None:
        with contextlib.suppress(BrowserError):  # it has ended meanwhile
            self._chrome.post("Page.screencastFrameAck", self.session, sessionId=number)
            if self._restless:
                self._look_soon()

    def _look_soon(self) -> None:
        if not self._looking:
            self._looking = True
            timer = threading.Timer(0.25, self._last_look, (self._count,))
            timer.daemon = True
            timer.start()

    def _last_look(self, count: int) -> None:
        """Chrome drops pictures while it waits for seen(), and does not send them
        later. So after the last one we look for ourselves, until two looks in a
        row have found the same: then the page is at rest, and shown as it is."""
        self._looking = False
        if not self._viewers or self.dialog is not None or self._unseen:
            return
        if count != self._count:  # they are coming, so it is not over
            self._look_soon()
            return
        with contextlib.suppress(BrowserError):
            self._in_look_until = time.monotonic() + 5.0
            try:
                data = self._chrome.call("Page.captureScreenshot", self.session, timeout=5, format="jpeg", quality=70)["data"]
            finally:
                self._in_look_until = time.monotonic() + 0.12
            if not self._viewers:
                return
            if data == self._looked and data == self._shown:
                self._restless = False
                return
            self._looked = data
            if count == self._count and data != self._shown:
                self._show(data, *self._size)
            self._look_soon()

    def go(self, action: str, url: str = "") -> None:
        """The buttons and the address field of the panel."""
        self._user_until = time.monotonic() + BY_USER
        if action == "open":
            host = host_of(url)
            if host is None:
                raise BrowserError("the address must begin with http:// or https://")
            self.allowed.add(host)
            self.by_model = False
            self._loading, self._last = True, time.monotonic()
            problem = self._chrome.call("Page.navigate", self.session, timeout=30, url=self._to_open(url)).get("errorText")
            if problem and problem != "net::ERR_ABORTED":
                raise BrowserError(problem)
        elif action == "stop":
            self._chrome.call("Page.stopLoading", self.session)
        elif action in ("back", "forward", "reload"):
            getattr(self, "_do_" + action)(None, None)
        else:
            raise BrowserError(f"unknown action {action!r}")

    def answer(self, accept: bool, text: str = "") -> None:
        if self.dialog is not None:
            self._user_until = time.monotonic() + BY_USER
            self._chrome.post("Page.handleJavaScriptDialog", self.session, accept=accept, promptText=text)

    def extent(self) -> int:
        """How wide what is on the page is. More than the page has: the rest is out of sight."""
        return int(self._chrome.call("Page.getLayoutMetrics", self.session, timeout=5)["cssContentSize"]["width"])

    def pick(self, x: float, y: float) -> dict | None:
        """The element at this place, for a remark of the user about it."""
        return self._chrome.call("Runtime.evaluate", self.session, timeout=3, returnByValue=True,
                                 expression=_PICK % (float(x), float(y)))["result"].get("value")

    def selection(self) -> str:
        found = self._chrome.call("Runtime.evaluate", self.session, returnByValue=True, expression=(
            "(() => { const e = document.activeElement; return e && e.selectionStart !== undefined && e.type !== 'password' "
            "? e.value.slice(e.selectionStart, e.selectionEnd) : String(getSelection()); })()"))
        return str(found["result"].get("value") or "")[:1_000_000]

    def input(self, event: dict) -> dict | None:
        """One thing that the mouse or the keyboard does. Does not wait for the
        page, nor for the model. Returns a list that Chrome would show in a
        window of its own, which is in no picture."""
        kind = event.get("kind")
        if kind in ("down", "up", "key", "text", "choose"):
            self._used_at = time.monotonic()
            self._user_until = self._used_at + BY_USER
        if kind in ("move", "down", "up", "wheel"):
            x, y, modifiers = float(event["x"]), float(event["y"]), int(event.get("modifiers", 0))
            if kind == "wheel":
                self._chrome.post("Input.dispatchMouseEvent", self.session, type="mouseWheel", x=x, y=y, modifiers=modifiers,
                                  deltaX=float(event.get("dx", 0)), deltaY=float(event.get("dy", 0)))
                return None
            button = event.get("button") if event.get("button") in ("left", "middle", "right") else "none"
            if kind == "down" and button == "left" and (found := self._list_at(x, y)):
                return found
            self._chrome.post(
                "Input.dispatchMouseEvent", self.session, x=x, y=y, modifiers=modifiers, button=button,
                type={"move": "mouseMoved", "down": "mousePressed", "up": "mouseReleased"}[kind],
                **({"buttons": {"left": 1, "right": 2, "middle": 4}.get(button, 0)} if kind != "up" else {}),
                **({"clickCount": max(1, min(int(event.get("count", 1)), 3))} if kind != "move" else {}))
        elif kind == "key":
            key, code = str(event["key"])[:30], str(event.get("code", ""))[:30]
            modifiers, number = int(event.get("modifiers", 0)), int(event.get("number", 0))
            text = "\r" if key == "Enter" else key if len(key) == 1 and not modifiers & ~8 else ""
            command = _EDITING.get(key.lower()) if modifiers & ~8 == 2 else None
            params = {"key": key, "code": code, "windowsVirtualKeyCode": number, "modifiers": modifiers}
            if event.get("up"):
                self._chrome.post("Input.dispatchKeyEvent", self.session, type="keyUp", **params)
            else:
                self._chrome.post("Input.dispatchKeyEvent", self.session, type="keyDown" if text else "rawKeyDown", **params,
                                  **({"text": text} if text else {}), **({"commands": [command]} if command else {}))
        elif kind == "text":  # from an input method, or pasted
            self._chrome.post("Input.insertText", self.session, text=str(event["text"])[:1_000_000])
        elif kind == "choose":
            self._chrome.call("Runtime.evaluate", self.session, userGesture=True, expression=_CHOOSE % int(event["index"]))
        elif kind == "seen":
            self.seen()
        else:
            raise BrowserError(f"unknown input {kind!r}")
        return None

    def _list_at(self, x: float, y: float) -> dict | None:
        try:
            found = self._chrome.call("Runtime.evaluate", self.session, timeout=2, returnByValue=True, expression=_LIST_AT % (x, y))
        except BrowserError:
            return None  # a page that is busy gets the click as it is
        return found["result"].get("value")

    def _result(self, lines: list[str]) -> dict:
        if self.crashed:
            raise BrowserError("the page has crashed. Open it again")
        self._ask_title()
        notes, self._notes = list(dict.fromkeys(self._notes)), []
        if (self.title.strip() == "安全限制" and not is_local(host_of(self.url))
                and any("当前网络存在风险" in line for line in self._before[:12])):
            notes.append("site_access_restricted: The site reports a network restriction. Stop retrying and tell the user.")
        return self._hide({"snapshot_id": self.snapshot, "url": self.url, "title": self.title, "lines": lines, "labels": {r: self._labels[r] for r in self._live}, "notes": notes})

    def _hide(self, found):
        """Without the passwords: a page may show one, or send it in its address."""
        if not self._secrets:
            return found
        if isinstance(found, str):
            for secret in sorted(self._secrets, key=len, reverse=True):
                found = found.replace(secret, "••••")
            return found
        if isinstance(found, list):
            return [self._hide(x) for x in found]
        if isinstance(found, dict):
            return {k: self._hide(v) for k, v in found.items()}
        return found

    def _ask_title(self) -> None:
        url = self.url
        try:
            title = self._chrome.call("Runtime.evaluate", self.session, expression="document.title", returnByValue=True)["result"].get("value", "")
        except BrowserError:
            title = ""
        title = str(title)[:300]
        if title != self.title and url == self.url:
            self.title = title
            self._changed()

    def _settle(self, longest: float, opened: str = "") -> None:
        """Until the page has loaded and is quiet, or it takes too long: some never are.
        opened: the address of a new page. One of the web is done when its text is: advertisements load on and on."""
        begun = time.monotonic()
        end, text, since, looked = begun + longest, 0, begun, begun
        web = bool(opened) and not is_local(host_of(opened))
        if web:
            end = begun + max(longest, EMPTY)
        time.sleep(0.08)  # what an action sets off begins a little later
        while time.monotonic() < end and not self.crashed:
            if not self._loading and not self._requests and time.monotonic() - self._last > QUIET:
                return
            now = time.monotonic()
            if web and now - looked > 0.4:
                looked, found = now, self._text_length()
                if found != text:
                    text, since = found, now
                elif text > 200 and now - since > STILL:
                    return
                if text > 200 and now > begun + longest:
                    return  # it still grows, but there is something to read
            time.sleep(0.04)

    def _pause(self, seconds: float) -> None:
        """Let it run: an animation, a countdown, a test of the page by itself."""
        end = time.monotonic() + min(seconds, LONGEST_PAUSE)
        while time.monotonic() < end and not self.crashed:
            time.sleep(0.05)

    def _text_length(self) -> int:
        """0 as well while the page is being read, and its text may end anywhere."""
        try:
            said = self._chrome.call("Runtime.evaluate", self.session, timeout=2, returnByValue=True,
                                     expression="document.readyState === 'loading' || !document.body ? 0 : document.body.innerText.length")
        except BrowserError:
            return 0
        found = said.get("result", {}).get("value")
        return found if isinstance(found, int) else 0

    # -- the page as text ------------------------------------------------------------------

    def _read(self, full=False) -> list[str]:
        lines: list[str] = []
        self._live = {}
        self._truncated = False
        self._walk_frame(self.session, None, 0, lines, full)
        # Retain identities for safe relocation, never retain detached DOM nodes.
        if len(self._refs) > len(self._live):
            self._refs = {r: self._refs[r] for r in self._live}
            self._nodes = {node: r for r, node in self._refs.items()}
            self._labels = {r: self._labels[r] for r in self._live}
        if len(self._identity) > len(self._live) + MAX_STALE:
            stale = [r for r in self._identity if r not in self._live]
            for r in stale[:-MAX_STALE]:
                del self._identity[r]
                self._positions.pop(r, None)
        self._before = lines
        return lines

    def _walk_frame(self, session: str, frame: str | None, depth: int, lines: list[str], full=False) -> None:
        try:
            nodes = self._chrome.call("Accessibility.getFullAXTree", session, timeout=20, **({"frameId": frame} if frame else {}))["nodes"]
        except BrowserError:
            if frame is None:
                raise
            self._truncated = True
            return  # it has gone meanwhile
        by_id = {n["nodeId"]: n for n in nodes}

        def walk(node: dict, depth: int, above: str) -> None:
            if len(lines) >= MAX_LINES:
                self._truncated = True
                return
            role, name = node.get("role", {}).get("value", ""), " ".join(str(node.get("name", {}).get("value", "")).split())
            line = None
            if full:
                line = self._line(session, node, role or "generic", name)
            elif role in ("alert", "status", "dialog"):
                line = role + " " + name
            elif not node.get("ignored") and role not in _SILENT and (name or role in _ACTIVE or role == "Iframe"):
                # a text that its parent has as a name already
                if role != "StaticText":
                    line = self._line(session, node, role, name)
                elif name not in above:
                    line = name[:1000]
            if line is not None:
                if target := self._nodes.get((session, node.get("backendDOMNodeId"))):
                    self._positions[target] = len(lines)
                    if target in self._live:
                        self._live[target] = (session, frame, *self._live[target][-2:])
                        self._identity.setdefault(target, self._live[target])
                lines.append("  " * depth + line)
                depth += 1
                above = name
            if role == "Iframe":
                self._enter(session, node, depth, lines, full)
                return
            for child in node.get("childIds", []):
                if child in by_id:
                    walk(by_id[child], depth, above)

        if nodes:
            walk(nodes[0], depth, "")
        # The recursive closure otherwise holds the entire AX tree until cyclic GC.
        by_id.clear()

    def _enter(self, session: str, node: dict, depth: int, lines: list[str], full=False) -> None:
        if depth > 12:
            self._truncated = True
            return
        try:
            frame = self._chrome.call("DOM.describeNode", session, backendNodeId=node["backendDOMNodeId"])["node"].get("frameId")
        except (BrowserError, KeyError):
            self._truncated = True
            return
        own = self._frames.get(frame)
        self._walk_frame(own or session, None if own else frame, depth, lines, full)

    def _line(self, session: str, node: dict, role: str, name: str) -> str:
        role = {"DisclosureTriangle": "button", "Iframe": "frame"}.get(role, role)
        properties = {p["name"]: p["value"].get("value") for p in node.get("properties", [])}
        line = role + (f" {name[:500]!r}" if name else "")
        if role == "heading" and properties.get("level"):
            line = f"heading {properties['level']} {name[:500]!r}"
        if node.get("role", {}).get("value") in _ACTIVE and "backendDOMNodeId" in node:
            ref = self._ref((session, node["backendDOMNodeId"]), line)
            identity = (session, node.get("frameId"), node["role"]["value"], node.get("name", {}).get("value", ""))
            if ref in self._identity and self._identity[ref][-2:] != identity[-2:]:
                self._nodes.pop((session, node["backendDOMNodeId"]))
                ref = self._ref((session, node["backendDOMNodeId"]), line)
            self._live[ref] = identity
            line += f" [{ref}]"
        value = node.get("value", {}).get("value")
        if value not in (None, "") and role not in ("heading", "option"):
            line += f" = {str(value)[:300]!r}"
        for state in ("checked", "pressed", "expanded", "selected", "disabled", "required", "invalid", "readonly"):
            found = properties.get(state)
            if found not in (None, False, "false") or (state == "expanded" and found is False):
                line += f" ({state}{'' if found in (True, 'true') else '=no' if found in (False, 'false') else f'={found}'})"
        return line

    def _ref(self, node: tuple[str, int], label: str) -> str:
        ref = self._nodes.get(node)
        if ref is None:
            ref = self._nodes[node] = f"e{next(self._numbers)}"
            self._refs[ref] = node
        self._labels[ref] = label
        return ref

    # -- acting ---------------------------------------------------------------------------------

    def _on(self, ref: str, function: str, *arguments):
        """Run a function on the element. Returns its result."""
        if ref not in self._refs:
            raise BrowserError(f"there is no {ref} on this page (any more). Read the page for the refs of today")
        session, node = self._refs[ref]
        try:
            element = self._chrome.call("DOM.resolveNode", session, backendNodeId=node)["object"]["objectId"]
            try:
                answer = self._chrome.call("Runtime.callFunctionOn", session, objectId=element, functionDeclaration=function,
                                           arguments=[{"value": a} for a in arguments], returnByValue=True, userGesture=True)
            finally:
                self._chrome.post("Runtime.releaseObject", session, objectId=element)
        except BrowserError as e:
            if re.search(r"No node|not belong|detached", str(e)):
                raise BrowserError(f"{ref} is not on the page any more. Read the page again") from e
            raise
        if "exceptionDetails" in answer:
            raise BrowserError(f"{ref}: {(answer['exceptionDetails'].get('exception') or {}).get('description', 'failed')[:300]}")
        return answer["result"].get("value")

    def _aim(self, ref: str) -> tuple[float, float]:
        found = self._on(ref, _AIM)
        if "problem" in found:
            raise BrowserError(f"{ref} ({self._labels.get(ref)}) cannot be used: {found['problem']}")
        session, _ = self._refs[ref]
        x, y = found["x"], found["y"]
        # inside a frame in the same process these are relative to that frame; the
        # browser knows where the element is in the window
        node = self._refs[ref][1]
        quads = self._chrome.call("DOM.getContentQuads", session, backendNodeId=node)["quads"]
        if quads:
            x, y = sum(quads[0][::2]) / 4, sum(quads[0][1::2]) / 4
        if session != self.session:  # and here relative to the frame, which is somewhere in the page
            dx, dy = self._frame_place(session)
            x, y = x + dx, y + dy
        return x, y

    def _frame_place(self, session: str) -> tuple[float, float]:
        frame = next((target for target, s in self._frames.items() if s == session), None)
        for parent in (self.session, *self._frames.values()):
            try:
                owner = self._chrome.call("DOM.getFrameOwner", parent, frameId=frame)["backendNodeId"]
                box = self._chrome.call("DOM.getBoxModel", parent, backendNodeId=owner)["model"]["content"]
            except BrowserError:
                continue
            dx, dy = self._frame_place(parent) if parent != self.session else (0, 0)
            return box[0] + dx, box[1] + dy
        raise BrowserError("the frame of this element is gone. Read the page again")

    def _mouse(self, type: str, x: float, y: float, **more) -> None:
        self._chrome.call("Input.dispatchMouseEvent", self.session, type=type, x=x, y=y, **more)

    def _do_click(self, ref: str, text) -> None:
        x, y = self._aim(ref)
        self._pointer = [x, y, self._pointer[2] + 1]
        self._mouse("mouseMoved", x, y)
        self._mouse("mousePressed", x, y, button="left", clickCount=1)
        self._mouse("mouseReleased", x, y, button="left", clickCount=1)

    def _do_hover(self, ref: str, text) -> None:
        self._mouse("mouseMoved", *self._aim(ref))

    def _do_type(self, ref: str, text: str) -> None:
        """Replaces what is in the field."""
        field = self._on(ref, _FIELD)
        if field["type"] == "password" and text:
            # one the user has given for this site. It comes back in no result: a form may put it into an address
            self._secrets |= {text, quote(text), quote_plus(text)}
        if field["type"] in ("date", "time", "month", "week", "datetime-local", "range", "color"):
            if self._on(ref, _SET, text) != text:
                raise BrowserError(f"the field ({field['type']}) does not accept {text!r}. A date is written as 2026-12-31, a time as 13:45")
            return
        if not field["editable"] or field["readonly"]:
            raise BrowserError(f"{ref} ({self._labels.get(ref)}) is not a field that takes text")
        self._aim(ref)
        self._on(ref, _CLEAR)
        if text:
            self._chrome.call("Input.insertText", self.session, text=text)
        else:
            self._press("Delete")

    def _do_press(self, ref: str | None, text: str) -> None:
        if ref:
            self._on(ref, "function () { this.focus(); }")
        self._press(text)

    def _press(self, keys: str) -> None:
        *modifiers, key = [k.strip() for k in keys.split("+")] if len(keys) > 1 else [keys]
        mask = 0
        for m in modifiers:
            if m.lower() not in _MODIFIERS:
                raise BrowserError(f"unknown key {m!r}")
            mask |= _MODIFIERS[m.lower()]
        if key.lower() in _KEYS:
            name, code, typed = _KEYS[key.lower()]
        elif len(key) == 1:
            name, code, typed = key, ord(key.upper()) if key.isalnum() and key.isascii() else 0, key
        else:
            raise BrowserError(f"unknown key {key!r}. There are single characters and: {', '.join(n for n, *_ in _KEYS.values() if n != ' ')}, Space")
        params = {"key": name, "windowsVirtualKeyCode": code, "modifiers": mask, "code": f"Key{key.upper()}" if key.isalpha() and len(key) == 1 else name}
        typed = "" if mask & ~8 else typed
        self._chrome.call("Input.dispatchKeyEvent", self.session, type="keyDown" if typed else "rawKeyDown", **params, **({"text": typed} if typed else {}))
        self._chrome.call("Input.dispatchKeyEvent", self.session, type="keyUp", **params)

    def _do_select(self, ref: str, text: str) -> None:
        answer = self._on(ref, _SELECT, text)
        if "problem" in answer:
            raise BrowserError(answer["problem"])

    def _do_scroll(self, ref: str | None, text: str | None) -> None:
        if ref:
            self._aim(ref)
            return
        if text not in (None, "", "down", "up"):
            raise BrowserError("scroll takes a ref, or as text up or down")
        self._mouse("mouseWheel", self._size[0] / 2, self._size[1] / 2, deltaX=0, deltaY=-600 if text == "up" else 600)

    def _do_back(self, ref, text, step: int = -1) -> None:
        history = self._chrome.call("Page.getNavigationHistory", self.session)
        at = history["currentIndex"] + step
        if not 0 <= at < len(history["entries"]) or history["entries"][at]["url"] == "about:blank":
            raise BrowserError("there is no page in that direction")
        self._chrome.call("Page.navigateToHistoryEntry", self.session, entryId=history["entries"][at]["id"])

    def _do_forward(self, ref, text) -> None:
        self._do_back(ref, text, 1)

    def _do_reload(self, ref, text) -> None:
        self._chrome.call("Page.reload", self.session)

    def _do_wait(self, ref, text: str) -> None:
        """Until a line of the page has this text, for content that comes later."""
        end, wanted = time.monotonic() + WAIT, text.strip().lower()
        while not any(wanted in line.lower() for line in self._read()):
            if time.monotonic() > end:
                self._notes.append(f"{text!r} has not appeared within {WAIT:.0f} seconds.")
                return
            time.sleep(0.5)

    def _do_resize(self, ref, text: str) -> None:
        """Like the screen of a phone or a tablet, or back to that of the panel or the window."""
        name = text.strip().lower()
        if name in ("desktop", "computer", "reset"):
            self._device = None
            if self._viewers:
                self._emulate()
            else:
                self._size = SIZE
                self._chrome.call("Emulation.clearDeviceMetricsOverride", self.session)
                self._chrome.call("Emulation.setTouchEmulationEnabled", self.session, enabled=False)
            return
        found = re.fullmatch(r"(\d{3,4})\s*[x×]\s*(\d{3,4})", name)
        if name not in DEVICES and not found:
            raise BrowserError("resize takes mobile, tablet, desktop, or a size like 1024x768")
        self._device = DEVICES[name] if name in DEVICES else (min(int(found[1]), 2560), min(int(found[2]), 2000), 1.0, False)
        self._emulate()

    def _do_upload(self, ref: str, text: str) -> None:
        """text: the files, one per line, absolute: the tool has checked that they belong to the project."""
        if self._on(ref, _FIELD)["type"] != "file":
            raise BrowserError(f"{ref} ({self._labels.get(ref)}) is not a field for files")
        files = [line.strip() for line in text.splitlines() if line.strip()]
        session, node = self._refs[ref]
        self._chrome.call("DOM.setFileInputFiles", session, files=files, backendNodeId=node)


