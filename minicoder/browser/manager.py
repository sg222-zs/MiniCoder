"""One Chrome with a tab for each conversation that uses the browser."""

import shutil
import threading
from collections.abc import Callable
from pathlib import Path

from .chrome import BrowserError, Chrome
from .servers import MAX_LOG, Servers
from .tab import Tab

METHODS = ("open", "read", "act", "screenshot", "console", "check")


class Browser:
    """Starts Chrome with the first page and ends it with the last one. Its
    methods may be called from any thread."""

    def __init__(self, profile: Path | None = None, on_change: Callable[[], None] = lambda: None):
        """on_change(): the state() of some tab is another one. From any thread."""
        self._profile = profile
        self._changed = on_change
        self.servers = Servers(on_change)
        self._chrome: Chrome | None = None
        self._tabs: dict[str, Tab] = {}  # by conversation
        self._lock = threading.RLock()

    def call(self, owner: str, method: str, arguments: dict) -> dict:
        """What the tools ask for. Raises BrowserError."""
        if method.startswith("server_"):
            return self._server(owner, method.removeprefix("server_"), arguments)
        if method not in METHODS:
            raise BrowserError(f"unknown method {method!r}")
        if method == "check" and owner not in self._tabs:
            return {"entries": None}
        tab = self._tab(owner, create=method == "open")
        try:
            return getattr(tab, method)(**arguments)
        except TypeError as e:
            raise BrowserError(f"{method}: {e}") from e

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

    def _tab(self, owner: str, create: bool) -> Tab:
        with self._lock:
            if self._chrome is not None and self._chrome.closed:
                self._end()
            tab = self._tabs.get(owner)
            if tab is not None and not (create and tab.crashed):
                return tab
            if not create:
                raise BrowserError("no page is open. Call browser_open first")
            if tab is not None:
                self.close_tab(owner)
            if self._chrome is None:
                self._chrome = Chrome(self._event, self._profile)
            # in a window of its own: one that is behind another tab is not drawn
            target = self._chrome.call("Target.createTarget", url="about:blank", newWindow=True)["targetId"]
            session = self._chrome.call("Target.attachToTarget", targetId=target, flatten=True)["sessionId"]
            tab = self._tabs[owner] = Tab(self._chrome, target, session, self._changed)
            self._changed()
            return tab

    def tab(self, owner: str, create: bool = False) -> Tab:
        """For the panel. Raises BrowserError if there is none."""
        return self._tab(owner, create)

    def state(self, owner: str) -> dict | None:
        tab = self._tabs.get(owner)
        return tab.state() if tab is not None and self._chrome is not None and not self._chrome.closed else None

    def forget(self) -> None:
        """Cookies, logins and whatever else the pages have left. Closes all tabs."""
        with self._lock:
            self._end()
            if self._profile is not None:
                shutil.rmtree(self._profile, ignore_errors=True)
        self._changed()

    def _event(self, method: str, params: dict, session: str | None) -> None:
        if session is not None:
            for tab in list(self._tabs.values()):
                if tab.owns(session):
                    tab.happened(method, params, session)
                    return

    def close_tab(self, owner: str) -> None:
        with self._lock:
            tab = self._tabs.pop(owner, None)
            if tab is None or self._chrome is None:
                return
            if not self._tabs:
                self._end()
                self._changed()
                return
            try:
                self._chrome.call("Target.closeTarget", targetId=tab.target)
            except BrowserError:
                pass  # it is gone already
        self._changed()

    def _end(self) -> None:
        chrome, self._chrome = self._chrome, None
        self._tabs.clear()
        if chrome is not None:
            chrome.close()

    def close(self) -> None:
        self.servers.close()
        with self._lock:
            self._end()
