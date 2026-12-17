"""One Chrome for all conversations, each with tabs of its own.

The user and the model share the tabs of a conversation. They have numbers, which are
not used again, so an old one never means another page. One tab is in front: that is
the one the panel shows, and the one the model sees if it does not name any.
"""

import itertools
import shutil
import threading
from collections.abc import Callable
from pathlib import Path

from ..webpage import host_of, is_local
from .chrome import BrowserError, Chrome
from .servers import MAX_LOG, Servers
from .tab import Tab

METHODS = ("open", "read", "act", "screenshot", "console", "check")
MAX_TABS = 8  # of one conversation. Each is a process of its own


class Shelf:
    """The tabs of one conversation."""

    def __init__(self):
        self.tabs: dict[int, Tab] = {}
        self.front = 0
        self.acted = 0  # where the model has done something last
        self.numbers = itertools.count(1)
        self.refs = itertools.count(1)  # for all of them: a ref says by itself which tab it is in

    def list(self) -> str:
        return "\n".join(f"{n}: {t.url[:200]}" for n, t in self.tabs.items())


class Browser:
    """Starts Chrome with the first page and ends it with the last one. Its
    methods may be called from any thread."""

    def __init__(self, profile: Path | None = None, on_change: Callable[[], None] = lambda: None):
        """on_change(): the state() of some tab is another one. From any thread."""
        self._profile = profile
        self._changed = on_change
        self.servers = Servers(on_change)
        self._chrome: Chrome | None = None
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
        if method == "check":
            tab = self._own_page(owner)
            if tab is None:
                return {"entries": None}
        elif method == "open":
            tab = self._place(owner, str(arguments.get("url")), number, by_model=True)
        else:
            tab = self.tab(owner, number)
        shelf = self._shelves[owner]
        # what it turns to comes to the front. While it stays there, the user may look at another one
        if method == "open" or (method == "act" and shelf.acted != tab.number):
            shelf.front = shelf.acted = tab.number
            self._changed()
        try:
            result = getattr(tab, method)(**arguments)
        except TypeError as e:
            raise BrowserError(f"{method}: {e}") from e
        return {**result, "tab": tab.number, **({"tabs": shelf.list()} if len(shelf.tabs) > 1 else {})}

    def _own_page(self, owner: str) -> Tab | None:
        """A page of this computer, if one is open: the one in front, or any."""
        shelf = self._shelves.get(owner)
        tabs = sorted(shelf.tabs.values(), key=lambda t: t.number != shelf.front) if shelf is not None else []
        return next((t for t in tabs if is_local(host_of(t.url))), None)

    def _server(self, owner: str, method: str, arguments: dict) -> dict:
        if method == "start":
            server = self.servers.start(owner, **arguments)
            return {**server.state(), "log": server.tail(15)}
        if method == "stop":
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
        with self._lock:
            if number:
                tab = self.tab(owner, number)
                tab.by_model = by_model
            else:
                if self._chrome is not None and self._chrome.closed:
                    self._end()
                tabs = list(self._shelves.setdefault(owner, Shelf()).tabs.values()) if number is None else []
                tab = next((t for t in tabs if t.url.rstrip("/") == url.rstrip("/")), None) \
                    or next((t for t in reversed(tabs) if by_model and t.by_model), None)
            if tab is None:
                tab = self._make(owner)
                tab.by_model = by_model
            elif tab.crashed:
                self._drop(tab)
                tab = self._make(owner, tab.number)
            return tab

    def _make(self, owner: str, number: int = 0) -> Tab:
        shelf = self._shelves.setdefault(owner, Shelf())
        if len(shelf.tabs) >= MAX_TABS:
            raise BrowserError(f"{MAX_TABS} tabs are open, and that is the limit. Use one of them:\n{shelf.list()}")
        if self._chrome is None:
            self._chrome = Chrome(self._event, self._profile)
        # in a window of its own: one that is behind another tab is not drawn
        target = self._chrome.call("Target.createTarget", url="about:blank", newWindow=True)["targetId"]
        session = self._chrome.call("Target.attachToTarget", targetId=target, flatten=True)["sessionId"]
        tab = Tab(self._chrome, target, session, self._changed, shelf.refs, lambda url: self._window(owner, tab, url))
        tab.number = number or next(shelf.numbers)
        shelf.tabs[tab.number] = tab
        self._changed()
        return tab

    def _window(self, owner: str, opener: Tab, url: str) -> None:
        """The user has clicked something that opens a new window."""
        try:
            self.visit(owner, url, 0)
        except BrowserError:  # too many, or not an address
            opener.go("open", url)

    # -- for the panel ---------------------------------------------------------------------

    def visit(self, owner: str, url: str, number: int | None = None) -> None:
        """The user wants to see this address, in this tab or (0) in a new one."""
        tab = self._place(owner, url, number, by_model=False)
        self.show(owner, tab.number)
        tab.go("open", url)

    def show(self, owner: str, number: int) -> None:
        self._shelves[owner].front = self.tab(owner, number).number
        self._changed()

    def state(self, owner: str) -> dict | None:
        shelf = self._shelves.get(owner)
        if shelf is None or not shelf.tabs or self._chrome is None or self._chrome.closed:
            return None
        return {"front": shelf.front, "tabs": [{"id": t.number, **t.state()} for t in list(shelf.tabs.values())]}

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
        for tab in [tab for shelf in list(self._shelves.values()) for tab in list(shelf.tabs.values())] if session is not None else ():
            if tab.owns(session):
                tab.happened(method, params, session)
                return

    # -- the end -----------------------------------------------------------------------------

    def close_tab(self, owner: str, number: int | None = None) -> None:
        """Without a number all of them: the conversation is over."""
        with self._lock:
            shelf = self._shelves.get(owner)
            if shelf is None:
                return
            order = list(shelf.tabs)
            closed = [shelf.tabs.pop(n) for n in (order if number is None else [number]) if n in shelf.tabs]
            if number is None:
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
        for shelf in self._shelves.values():
            shelf.tabs.clear()
        if chrome is not None:
            chrome.close()

    def close(self) -> None:
        self.servers.close()
        with self._lock:
            self._end()
