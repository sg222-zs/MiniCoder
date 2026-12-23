"""Starts a Chrome of our own and speaks the DevTools protocol with it.

No Playwright and no WebSocket library: the protocol is JSON, and Chrome reads it
from a pipe (--remote-debugging-pipe), each message ended by a zero byte. A
pipe is also safer than the usual port, which every program on this computer could
use to read pages and cookies. And when we are gone, however that happened, the
pipe closes and Chrome ends.

It has a profile of its own. The user's logins are not in it.

The desktop starts a window only in external mode. An explicit
MINICODER_BROWSER_WINDOW=0 selects headless mode using the same profile.
"""

import itertools
import json
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path

from ..local_sandbox import SECRET_NAMES

PROFILE = Path.home() / ".minicoder" / "browser"
NAMES = ("google-chrome-stable", "google-chrome", "chromium", "chromium-browser", "microsoft-edge-stable", "microsoft-edge", "brave-browser")
PLACES = (
    *(os.path.join(os.environ.get(root, ""), *rest) for root in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA")
      for rest in (("Google", "Chrome", "Application", "chrome.exe"), ("Microsoft", "Edge", "Application", "msedge.exe"))
      if os.environ.get(root)),
)
SIZE = (1280, 800)
FLAGS = (
    "--remote-debugging-pipe", "--no-first-run", "--no-default-browser-check", "--disable-sync", "--disable-extensions",
    "--disable-background-networking", "--disable-component-update", "--mute-audio", "--hide-scrollbars",
    # or it would ask for the password of the user's keyring
    "--password-store=basic",
    # it took 250 MB of the user's disk after a week, most of it copies of pages and models for features nobody uses here
    "--disk-cache-size=67108864", "--disable-features=OptimizationGuideModelDownloading,OptimizationHints",
)


def windowed(wanted: bool = False) -> bool:
    said = os.environ.get("MINICODER_BROWSER_WINDOW", "").strip()
    return said == "1" if said in ("0", "1") else wanted


def language() -> str:
    """The language of the system as websites want it, like zh-CN. en-US if it cannot be found."""
    if os.name == "nt":
        import ctypes

        found = ctypes.create_unicode_buffer(85)
        if ctypes.windll.kernel32.GetUserDefaultLocaleName(found, 85):
            return found.value or "en-US"
        return "en-US"
    for name in ("LC_ALL", "LC_MESSAGES", "LANG"):
        value = os.environ.get(name, "").split(".")[0].split("@")[0]
        if value and value not in ("C", "POSIX"):
            return value.replace("_", "-")
    return "en-US"


def flags(window: bool) -> list[str]:
    lang = language()
    # zh-CN wants zh as well, and English after it: many sites have nothing else
    accept = ",".join(dict.fromkeys([lang, lang.split("-")[0], "en-US", "en"]))
    return [*FLAGS, f"--lang={lang}", f"--accept-lang={accept}",
            *(["--no-startup-window"] if window else ["--headless=new", f"--window-size={SIZE[0]},{SIZE[1]}"])]


class BrowserError(RuntimeError):
    """With a text for the model."""


def find() -> str:
    named = os.environ.get("MINICODER_CHROME")
    if named:
        if shutil.which(named) is None:
            raise BrowserError(f"MINICODER_CHROME names {named}, which is not there")
        return named
    found = next((path for name in NAMES if (path := shutil.which(name))), None) or next((p for p in PLACES if os.path.isfile(p)), None)
    if found is None:
        raise BrowserError("no browser was found. The user has to install Google Chrome, Chromium or Microsoft Edge, "
                           "or name one in MINICODER_CHROME")
    return found


class Chrome:
    """One process. on_event(method, params, session) is called by the thread
    that reads, so it must not wait for an answer: it uses post(), not call()."""

    def __init__(self, on_event: Callable[[str, dict, str | None], None], profile: Path | None = None, window: bool = False):
        self._on_event = on_event
        self._ids = itertools.count(1)
        self._waiting: dict[int, queue.SimpleQueue] = {}
        self._lock = threading.Lock()  # one writer at a time
        self._temporary: str | None = None
        self.closed = False
        self.window = windowed(window)  # False: headless
        program = find()
        try:
            self._start(program, profile)
        except BrowserError:
            if profile is None:
                raise
            self._start(program, None)  # the profile is in use by another pocket_harness
        # each in a folder of its own named by its guid, until we know whose it is (manager.py)
        self.downloads = tempfile.mkdtemp(prefix="pocket-harness-downloads-")
        self.call("Browser.setDownloadBehavior", behavior="allowAndName", downloadPath=self.downloads, eventsEnabled=True)

    def _start(self, program: str, profile: Path | None) -> None:
        if profile is None:
            self._temporary = tempfile.mkdtemp(prefix="pocket-harness-browser-")
        else:
            profile.mkdir(parents=True, exist_ok=True, mode=0o700)
        _no_passwords(Path(profile or self._temporary))
        self.closed = False
        theirs_in, ours_out = os.pipe()
        ours_in, theirs_out = os.pipe()
        argv = [program, *flags(self.window), f"--user-data-dir={profile or self._temporary}", "about:blank"]
        options: dict = {}
        if os.name == "nt":
            import msvcrt

            handles = [msvcrt.get_osfhandle(fd) for fd in (theirs_in, theirs_out)]
            for handle in handles:
                os.set_handle_inheritable(handle, True)
            argv.insert(1, f"--remote-debugging-io-pipes={handles[0]},{handles[1]}")
            options["startupinfo"] = subprocess.STARTUPINFO(lpAttributeList={"handle_list": handles})
        else:
            # Chrome takes 3 and 4. A small program puts them there: preexec_fn is not safe with threads
            argv = [sys.executable, "-I", "-c", _MOVE, str(theirs_in), str(theirs_out), *argv]
            options |= {"pass_fds": (theirs_in, theirs_out), "start_new_session": True}  # Ctrl+C is not for it
        try:
            self._process = subprocess.Popen(
                argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                env={k: v for k, v in os.environ.items() if not SECRET_NAMES.search(k) or k.startswith("DBUS_")}, **options)
        except OSError as e:
            for fd in (ours_out, ours_in):
                os.close(fd)
            raise BrowserError(f"the browser does not start: {e}") from e
        finally:
            os.close(theirs_in)
            os.close(theirs_out)
        self._out = ours_out
        threading.Thread(target=self._read, args=(ours_in,), name="chrome", daemon=True).start()
        try:
            version = self.call("Browser.getVersion", timeout=20)
            self.version = version["product"]
            self.ua = version["userAgent"].replace("HeadlessChrome/", "Chrome/")
        except BrowserError:
            self.close()
            raise

    # -- the protocol ----------------------------------------------------------------

    def post(self, method: str, session: str | None = None, **params) -> int:
        """Send, and do not wait for the answer."""
        number = next(self._ids)
        self._write(number, method, session, params)
        return number

    def call(self, method: str, session: str | None = None, timeout: float = 15, **params) -> dict:
        number, answer = next(self._ids), queue.SimpleQueue()
        self._waiting[number] = answer
        try:
            self._write(number, method, session, params)
            reply = answer.get(timeout=timeout)
        except queue.Empty:
            raise BrowserError(f"the browser does not answer ({method})") from None
        finally:
            self._waiting.pop(number, None)
        if reply is None:
            raise BrowserError("the browser has ended")
        if "error" in reply:
            raise BrowserError(f"{method}: {reply['error'].get('message')}")
        return reply["result"]

    def _write(self, number: int, method: str, session: str | None, params: dict) -> None:
        message = {"id": number, "method": method, "params": params, **({"sessionId": session} if session else {})}
        data = memoryview(json.dumps(message).encode() + b"\0")
        with self._lock:
            if self.closed:
                raise BrowserError("the browser has ended")
            try:
                while data:
                    data = data[os.write(self._out, data):]
            except OSError as e:
                raise BrowserError("the browser has ended") from e

    def _read(self, fd: int) -> None:
        parts: list[bytes] = []  # joined only once the message is complete: a picture comes in many
        with os.fdopen(fd, "rb", buffering=0) as stream:
            while True:
                try:
                    chunk = stream.read(1 << 20)
                except OSError:
                    break
                if not chunk:
                    break
                *done, rest = chunk.split(b"\0")
                for end in done:
                    self._heard(b"".join([*parts, end]))
                    parts = []
                if rest:
                    parts.append(rest)
        self.closed = True
        for answer in list(self._waiting.values()):
            answer.put(None)

    def _heard(self, line: bytes) -> None:
        try:
            message = json.loads(line)
        except ValueError:
            return
        if "id" in message:
            answer = self._waiting.get(message["id"])
            if answer is not None:
                answer.put(message)
            return
        try:
            self._on_event(message["method"], message.get("params", {}), message.get("sessionId"))
        except Exception as e:  # noqa: BLE001 -- this thread must go on, or nobody gets an answer any more
            print(f"browser event {message.get('method')}: {type(e).__name__}: {e}", file=sys.stderr)

    def close(self) -> None:
        """Safe to call more than once. The cookies are written down first."""
        if not self.closed:
            try:
                self.call("Browser.close", timeout=5)
            except BrowserError:
                pass
        with self._lock:
            if self._out is not None:
                os.close(self._out)
                self._out = None
            self.closed = True
        for give_up in (self._process.terminate, self._process.kill, None):
            try:
                self._process.wait(5)
                break
            except subprocess.TimeoutExpired:
                if give_up is not None:
                    give_up()
        if getattr(self, "downloads", None):  # not there if it never started
            shutil.rmtree(self.downloads, ignore_errors=True)
        if self._temporary is not None:
            for _ in range(10):  # its helpers may still be writing
                shutil.rmtree(self._temporary, ignore_errors=True)
                if not os.path.exists(self._temporary):
                    break
                time.sleep(0.1)
            self._temporary = None


def _no_passwords(profile: Path) -> None:
    """Chrome does not offer to keep the passwords that the user types here: autofill would then put them into
    fields for the model, which must never have them. Its settings are read when it starts."""
    file = profile / "Default" / "Preferences"
    try:
        settings = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        settings = {}
    if not isinstance(settings, dict):
        settings = {}
    settings["credentials_enable_service"] = False
    settings.setdefault("profile", {})["password_manager_enabled"] = False
    settings.setdefault("autofill", {})["profile_enabled"] = False  # addresses and the like, for the same reason
    try:
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(json.dumps(settings), encoding="utf-8")
    except OSError:
        pass  # then it asks, and the user says no


_MOVE = """\
import fcntl, os, sys
a, b = (fcntl.fcntl(int(n), fcntl.F_DUPFD, 10) for n in sys.argv[1:3])
os.dup2(a, 3); os.dup2(b, 4)
os.execv(sys.argv[3], sys.argv[3:])
"""
