"""One Chrome for all conversations, each with tabs of its own.

The user and the model share the tabs of a conversation. They have numbers, which are
not used again, so an old one never means another page. One tab is in front: that is
the one the panel shows, and the one the model sees if it does not name any.
"""

import itertools
import secrets
import shutil
import threading
import time
from collections.abc import Callable
from pathlib import Path

from ..webpage import host_of, is_local
from .chrome import BrowserError, Chrome
from .servers import MAX_LOG, Servers, listens, port_of
from .tab import Tab

METHODS = ("open", "read", "act", "screenshot", "console", "check")
MAX_TABS = 8  # of one conversation. Each is a process of its own
HAND_OVER = 900  # seconds that the model waits for the user to log in or the like


class Shelf:
    """The tabs of one conversation."""

    def __init__(self):
        self.contexts = {}
        self.manual = False
        self.tabs: dict[int, Tab] = {}
        self.front = 0
        self.present = 0
        self.acted = 0  # where the model has done something last
        self.numbers = itertools.count(1)
        self.refs = itertools.count(1)  # for all of them: a ref says by itself which tab it is in
        self.waiting: dict | None = None  # the model waits for the user to do this: {"tab", "reason"}
        self.downloaded: list[str] = []  # where the files are that the user has downloaded, the latest last
        self.done = threading.Event()
        self.stopped = False  # the turn was stopped while it waited
        self.ended: int | None = None  # the port of the server that the model has stopped itself

    def list(self) -> str:
        return "\n".join(f"{n}: {t._hide(t.url)[:200]}" for n, t in self.tabs.items())


class Browser:
    """Starts Chrome with the first page and ends it with the last one. Its
    methods may be called from any thread."""

    def __init__(self, profile: Path | None = None, on_change: Callable[[], None] = lambda: None, hand_over: bool = False,
                 folder: Callable[[str], str | None] = lambda owner: None, window: Callable[[], bool] = lambda: False):
        """on_change(): the state() of some tab is another one. From any thread.
        hand_over: there is a user who can see the tabs and take over (the desktop).
        folder(owner): the project of a conversation. What the user downloads goes into its downloads folder.
        window(): the user wants a real window, asked each time Chrome starts."""
        self._profile = profile
        self.hand_over = hand_over
        self._folder = folder
        self._wants_window = window
        self._downloads: dict[str, tuple[str, str]] = {}  # guid -> owner, name
        self._changed = on_change
        self.servers = Servers(on_change)
        self._chrome: Chrome | None = None
        self._attached = {}
        self._shelves: dict[str, Shelf] = {}  # by conversation
        self._lock = threading.RLock()

    # -- what the tools ask for --------------------------------------------------------

    def call(self, owner: str, method: str, arguments: dict) -> dict:
        """Raises BrowserError. `tab` in the arguments: its number, for open also 0, a new one."""
        if method.startswith("server_"):
            return self._server(owner, method.removeprefix("server_"), arguments)
        if method not in METHODS:
            raise BrowserError(f"unknown method {method!r}")
        arguments = dict(arguments)
        number = arguments.pop("tab", None)
        shelf = self._shelves.get(owner)
        if shelf and (shelf.manual or shelf.waiting) and method in ("act", "open", "check"):
            if method == "check":
                return {"entries": None}
            raise BrowserError("user in control")
        action = arguments.get("action")
        if method == "act" and action in ("tabs", "switch_tab", "close_tab"):
            if action != "tabs":
                if action == "close_tab" and number is None and shelf:
                    number = shelf.front
                if not number:
                    raise BrowserError("tab required")
                self.tab(owner, number)
                if action == "close_tab":
                    self.close_tab(owner, number)
                else:
                    self.show(owner, number)
                    shelf.acted = number
            tabs = list(shelf.tabs.values()) if shelf else []
            return {"tab": shelf.front if tabs else None, "pages": [
                {"tab": t.number, "url": t._hide(t.url), "title": t.title, "context": t.context} for t in tabs]}
        if method == "check":
            tab = self._own_page(owner)
            if tab is None:
                return {"entries": None}
        elif method == "open":
            display = arguments.pop("display", "auto")
            if display not in ("auto", "panel", "background"):
                raise BrowserError("unknown display mode")
            tab = self._place(owner, str(arguments.get("url")), number, by_model=True)
        else:
            tab = self.tab(owner, number)
        shelf = self._shelves[owner]
        if method == "open":
            tab.background = display == "background" or (display == "auto" and tab.context != "local")
            if not tab.background:
                shelf.present += 1
        elif method == "act" and tab.background and action in ("click", "type", "select", "press", "upload"):
            tab.background = False
            shelf.present += 1
            self._changed()
        # A new presentation request opens the panel once. Ordinary state updates do not.
        if method == "open" or (method == "act" and shelf.acted != tab.number):
            shelf.front = shelf.acted = tab.number
            self._changed()
        if method == "act" and arguments.get("action") == "handoff":
            result = self._wait_for_user(owner, tab, str(arguments.get("text") or ""))
            return {**result, "tab": tab.number, **({"tabs": shelf.list()} if len(shelf.tabs) > 1 else {})}
        try:
            previous = set(shelf.tabs)
            result = getattr(tab, method)(**arguments)
            opened = sorted(set(shelf.tabs)-previous)
            if opened:
                result.setdefault("changes", {})["new_tabs"] = opened
                tab._repeat = (None, 0)
            if self.hand_over and method in ("open", "act") and tab.context != "local" and tab.challenge():
                result = self._wait_for_user(owner, tab, "请完成人机验证")
        except TypeError as e:
            raise BrowserError(f"{method}: {e}") from e
        return {**result, "tab": tab.number, **({"tabs": shelf.list()} if len(shelf.tabs) > 1 else {})}

    def _wait_for_user(self, owner: str, tab: Tab, reason: str) -> dict:
        """The user logs in, gets through a check, or does whatever else only a person should do. The panel says
        what, and the model waits. If the page asked for a password or a captcha, it goes on by itself once that is
        gone; otherwise, or earlier, when the user says they are done."""
        if not self.hand_over:
            raise BrowserError("nobody can take over the browser here. Tell the user what is needed instead")
        if not reason.strip():
            raise BrowserError("handoff needs text: what the user should do, e.g. 'Log in to GitHub'")
        shelf = self._shelves[owner]
        shelf.done.clear()
        shelf.stopped = False
        watch = tab.asks_for_person()  # a login or a check: its end can be seen
        shelf.waiting, shelf.front = {"tab": tab.number, "reason": reason.strip()[:500], "auto": watch}, tab.number
        self._changed()  # the panel shows it, and what to do. A window comes up only if the user asks for it
        end, calm, how = time.monotonic() + HAND_OVER, 0, "timeout"
        try:
            while time.monotonic() < end:
                if shelf.done.wait(1.0):
                    how = "said"
                    break
                tab = self.tab(owner, tab.number)
                calm = calm + 1 if watch and not tab.crashed and not tab.asks_for_person() else 0
                if calm >= 4:  # allow time for the next login step
                    how = "seen"
                    break
        finally:
            shelf.waiting = None
            self._changed()
        if shelf.stopped:
            raise BrowserError("the user has stopped this")
        result = self.tab(owner, tab.number).read()
        said = {"said": "The user says they are done.", "seen": "The page does not ask for a login or a check any more: the user is done."}.get(how)
        said = f"{said} Look at the page as it is now: they may have gone elsewhere." if said else \
            f"The user has not answered within {HAND_OVER // 60} minutes. Tell them what is needed, and stop here."
        return {**result, "notes": [*result.get("notes", []), said]}

    def _approve(self, owner, tab, reason):
        shelf = self._shelves[owner]
        if not self.hand_over or shelf.waiting or shelf.manual:
            raise BrowserError("awaiting_approval: human confirmation required")
        shelf.done.clear()
        shelf.stopped = False
        shelf.waiting = {"tab": tab.number, "reason": reason, "approval": secrets.token_hex(12)}
        self._changed()
        try:
            if not shelf.done.wait(HAND_OVER) or shelf.stopped:
                raise BrowserError("approval denied or expired")
        finally:
            shelf.waiting = None
            self._changed()

    def resume(self, owner: str, stopped: bool = False, approval=None) -> None:
        """The user is done (the panel's button), or the turn was stopped. Nothing if nobody waits."""
        shelf = self._shelves.get(owner)
        if shelf is not None and shelf.waiting is not None:
            if not stopped and approval != shelf.waiting.get("approval"):
                return
            shelf.stopped = stopped
            shelf.done.set()

    def _own_page(self, owner: str) -> Tab | None:
        """A page of this computer, if one is open: the one in front, or any. Not one whose server
        the model has stopped: that it does not load is no error. After a crash it is one."""
        shelf = self._shelves.get(owner)
        tabs = sorted(shelf.tabs.values(), key=lambda t: t.number != shelf.front) if shelf is not None else []
        ended = shelf.ended if shelf is not None and shelf.ended and not listens(shelf.ended) else None
        return next((t for t in tabs if is_local(host_of(t.url)) and (ended is None or port_of(t.url) != ended)), None)

    def _server(self, owner: str, method: str, arguments: dict) -> dict:
        """What the model does with the server. The user's own buttons do not come through here."""
        shelf = self._shelves.get(owner)
        if method == "start":
            if shelf is not None:
                shelf.ended = None  # if it does not start again, that is an error
            server = self.servers.start(owner, **arguments, move=True)
            return {**server.state(), "log": server.tail(15), "instead_of": server.instead_of, "replaced": server.replaced}
        if method == "stop":
            server = self.servers.get(owner)
            if shelf is not None and server is not None and server.running and server.url:
                shelf.ended = port_of(server.url)
            return {"stopped": self.servers.stop(owner)}
        server = self.servers.get(owner)
        if server is None:
            raise BrowserError("no server was started. Start one first")
        return {**server.state(), "log": server.tail(MAX_LOG)}

    # -- finding and making tabs ---------------------------------------------------------

    def tab(self, owner: str, number: int | None = None) -> Tab:
        """The one in front, if none is named. Raises BrowserError if there is none."""
        with self._lock:
            if self._chrome is not None and self._chrome.closed:
                self._end()
            shelf = self._shelves.get(owner)
            if shelf is None or not shelf.tabs:
                raise BrowserError("no page is open. Call browser_open first")
            tab = shelf.tabs.get(shelf.front if number is None else number)
            if tab is None:
                raise BrowserError(f"there is no tab {number} (any more). Open are:\n{shelf.list()}")
            return tab

    def _place(self, owner: str, url: str, number: int | None, by_model: bool) -> Tab:
        """The tab for an address: the one that is named, or has it already, or that the
        model has opened before, or a new one. A page of the user is not replaced unasked."""
        context = "local" if is_local(host_of(url)) else "profile"
        with self._lock:
            if number:
                tab = self.tab(owner, number)
                if tab.context != context:
                    tab = None
                else:
                    tab.by_model = by_model
            else:
                if self._chrome is not None and self._chrome.closed:
                    self._end()
                tabs = list(self._shelves.setdefault(owner, Shelf()).tabs.values()) if number is None else []
                tabs = [t for t in tabs if t.context == context]
                tab = next((t for t in tabs if t.url.rstrip("/") == url.rstrip("/")), None) \
                    or next((t for t in reversed(tabs) if by_model and t.by_model), None)
            if tab is None:
                tab = self._make(owner, context=context)
                tab.by_model = by_model
            elif tab.crashed:
                self._drop(tab)
                tab = self._make(owner, tab.number, context)
            return tab

    def _make(self, owner: str, number: int = 0, context="local", popup=None) -> Tab:
        shelf = self._shelves.setdefault(owner, Shelf())
        if len(shelf.tabs) >= MAX_TABS:
            raise BrowserError(f"{MAX_TABS} tabs are open, and that is the limit. Use one of them:\n{shelf.list()}")
        if self._chrome is None:
            self._chrome = Chrome(self._event, self._profile, window=self._wants_window())
            self._chrome.call("Target.setAutoAttach", autoAttach=True, waitForDebuggerOnStart=True,
                              flatten=True, filter=[{"type": "page"}])
        window = {}
        if popup:
            target, session = popup
        else:
            if context != "profile":
                if context not in shelf.contexts:
                    cid = self._chrome.call("Target.createBrowserContext")["browserContextId"]
                    shelf.contexts[context] = cid
                    self._chrome.call("Browser.setDownloadBehavior", browserContextId=cid, behavior="allowAndName",
                                      downloadPath=self._chrome.downloads, eventsEnabled=True)
                window["browserContextId"] = shelf.contexts[context]
            new_window = not self._chrome.window or not any(t.context == context for t in shelf.tabs.values())
            target = self._chrome.call("Target.createTarget", url="about:blank", newWindow=new_window, **window)["targetId"]
            session = self._attached.pop(target, None)
            if not session:
                session = self._chrome.call("Target.attachToTarget", targetId=target, flatten=True)["sessionId"]
        tab = Tab(self._chrome, target, session, self._changed, shelf.refs, lambda *args: self._window(owner, tab, *args))
        tab.context, tab.manual = context, shelf.manual
        tab.confirm = lambda reason: self._approve(owner, tab, reason)
        tab.files = lambda: self._folder(owner)
        tab.number = number or next(shelf.numbers)
        shelf.tabs[tab.number] = tab
        if not popup:
            self._chrome.call("Page.getFrameTree", session)
        self._changed()
        return tab

    def _window(self, owner, opener, target, session, user):
        with self._lock:
            try:
                if self.tab(owner, opener.number) is not opener:
                    raise BrowserError("opener closed")
                if any(t.target == target for t in self._shelves[owner].tabs.values()):
                    self._chrome.post("Runtime.runIfWaitingForDebugger", session)
                    return
                tab = self._make(owner, context=opener.context, popup=(target, session))
                tab.allowed, tab.anywhere = opener.allowed.copy(), opener.anywhere
                tab.by_model = not user
                if user:
                    tab._user_until = opener._user_until
                    self.show(owner, tab.number)
                else:
                    tab._acted_at = time.monotonic()
                self._chrome.post("Runtime.runIfWaitingForDebugger", session)
            except BrowserError as exc:
                opener.note(str(exc))
                opener._chrome.post("Target.closeTarget", targetId=target)

    def control(self, owner, manual):
        shelf = self._shelves[owner]
        if manual and shelf.waiting:
            self.resume(owner, stopped=True)
        shelf.manual = manual
        for tab in list(shelf.tabs.values()):
            tab.manual = manual
            if not manual:
                tab._repeat = (None, 0)
        self._changed()

    # -- for the panel ---------------------------------------------------------------------

    def visit(self, owner: str, url: str, number: int | None = None) -> None:
        """The user wants to see this address, in this tab or (0) in a new one."""
        tab = self._place(owner, url, number, by_model=False)
        # Start navigation before the panel subscribes to the new target.
        try:
            tab.go("open", url)
        finally:
            self.show(owner, tab.number)

    def show(self, owner: str, number: int) -> None:
        self._shelves[owner].front = self.tab(owner, number).number
        if self._chrome.window:
            self.reveal(owner, number)
        self._changed()

    def reveal(self, owner: str, number: int | None = None) -> None:
        tab = self.tab(owner, number)
        if not self._chrome.window:
            raise BrowserError("内部模式仅在侧栏显示")
        self._chrome.call("Target.activateTarget", targetId=tab.target)

    def state(self, owner: str) -> dict | None:
        shelf = self._shelves.get(owner)
        if shelf is None or not shelf.tabs or self._chrome is None or self._chrome.closed:
            return None
        return {"front": shelf.front, "present": shelf.present, "manual": shelf.manual, "window": self._chrome.window,
                "waiting": shelf.waiting, "downloaded": shelf.downloaded,
                "tabs": [{"id": t.number, "generation": t.session, **t.state()} for t in list(shelf.tabs.values())]}

    def unwatch(self, owner: str, viewer: object) -> None:
        shelf = self._shelves.get(owner)
        for tab in list(shelf.tabs.values()) if shelf is not None else ():
            tab.unwatch(viewer)

    def forget(self) -> None:
        """Cookies, logins and whatever else the pages have left. Closes all tabs."""
        with self._lock:
            self._end()
            if self._profile is not None:
                shutil.rmtree(self._profile, ignore_errors=True)
        self._changed()

    def _event(self, method: str, params: dict, session: str | None) -> None:
        if session is None and method == "Target.attachedToTarget":
            info, child = params["targetInfo"], params["sessionId"]
            for shelf in list(self._shelves.values()):
                for opener in list(shelf.tabs.values()):
                    if opener.target == info.get("openerId"):
                        opener.happened(method, params, opener.session)
                        return
            self._attached[info["targetId"]] = child
            if params.get("waitingForDebugger"):
                self._chrome.post("Runtime.runIfWaitingForDebugger", child)
            return
        if method in ("Browser.downloadWillBegin", "Browser.downloadProgress"):
            self._download(method, params)
            return
        for tab in [tab for shelf in list(self._shelves.values()) for tab in list(shelf.tabs.values())] if session is not None else ():
            if tab.owns(session):
                tab.happened(method, params, session)
                return

    def _download(self, method: str, p: dict) -> None:
        """What the user starts, in the panel or in the window, goes into the project's downloads folder. What begins
        while the model acts is stopped: a page could make it fetch anything, so the user decides, by clicking it
        themselves. On the thread that reads."""
        if method == "Browser.downloadWillBegin":
            found = next(((owner, tab) for owner, shelf in list(self._shelves.items()) for tab in list(shelf.tabs.values())
                          if tab.target == p.get("frameId") or tab.owns_frame(p.get("frameId"))), None)
            if found is None or found[1].model_acts() or not self._folder(found[0]):
                self._chrome.post("Browser.cancelDownload", guid=p["guid"])
                if found is not None:
                    found[1].note(f"The page wanted to download {p.get('suggestedFilename') or p.get('url', '')[:200]!r}. Downloads are "
                                  "for the user: it was stopped. If the file is needed, ask the user to click it in the browser.")
                return
            self._downloads[p["guid"]] = (found[0], Path(p.get("suggestedFilename") or "download").name)
        elif p.get("state") in ("completed", "canceled") and p["guid"] in self._downloads:
            owner, name = self._downloads.pop(p["guid"])
            if p["state"] == "completed":
                threading.Thread(target=self._keep, args=(owner, p["guid"], name), daemon=True).start()

    def _keep(self, owner: str, guid: str, name: str) -> None:
        folder = Path(self._folder(owner) or ".") / "downloads"
        try:
            folder.mkdir(exist_ok=True)
            target = folder / name
            for n in itertools.count(2):  # not over a file that is there
                if not target.exists():
                    break
                target = folder / f"{Path(name).stem} ({n}){Path(name).suffix}"
            shutil.move(str(Path(self._chrome.downloads) / guid), target)
        except (OSError, AttributeError):
            return
        shelf = self._shelves.get(owner)
        if shelf is not None:
            shelf.downloaded = [*shelf.downloaded, str(target)][-5:]
            self._changed()

    # -- the end -----------------------------------------------------------------------------

    def close_tab(self, owner: str, number: int | None = None) -> None:
        """Without a number all of them: the conversation is over."""
        with self._lock:
            shelf = self._shelves.get(owner)
            if shelf is None:
                return
            order = list(shelf.tabs)
            closed = [shelf.tabs.pop(n) for n in (order if number is None else [number]) if n in shelf.tabs]
            if shelf.waiting is not None and shelf.waiting["tab"] not in shelf.tabs:  # gone with what was to be done there
                self.resume(owner, stopped=True)
            if not shelf.tabs:
                shelf.manual = False
            if number is None:
                if self._chrome and not self._chrome.closed:
                    for cid in shelf.contexts.values():
                        self._chrome.post("Target.disposeBrowserContext", browserContextId=cid)
                del self._shelves[owner]
            elif shelf.tabs and shelf.front == number:  # the one beside it
                shelf.front = next((n for n in order[order.index(number) + 1:]), max(shelf.tabs))
            if not any(s.tabs for s in self._shelves.values()):
                self._end()
            else:
                for tab in closed:
                    self._drop(tab)
        self._changed()

    def _drop(self, tab: Tab) -> None:
        for shelf in self._shelves.values():
            if shelf.tabs.get(tab.number) is tab:
                del shelf.tabs[tab.number]
        try:
            if self._chrome is not None:
                self._chrome.call("Target.closeTarget", targetId=tab.target)
        except BrowserError:
            pass  # it is gone already

    def _end(self) -> None:
        chrome, self._chrome = self._chrome, None
        self._attached.clear()
        for shelf in self._shelves.values():
            shelf.tabs.clear()
            shelf.contexts.clear()
        if chrome is not None:
            chrome.close()

    def close(self) -> None:
        self.servers.close()
        with self._lock:
            self._end()
