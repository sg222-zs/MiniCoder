"""Local servers of a project, to look at it in the browser.

    <project>/.minicoder/launch.json   {"configurations": [{"name": "web", "command": "npm run dev", "port": 5173}]}

Without such a file options() finds the usual ones. The format is that of Claude Code
(.claude/launch.json, which is read too), with `command` as a shorter way to write
`runtimeExecutable` and `runtimeArgs`.

They run outside the sandbox: inside, the network is one of its own, which the browser
cannot reach. So somebody has to agree to the command, see Permission. There is
one for each conversation, and it ends with the conversation, or with us.
"""

import contextlib
import json
import os
import re
import shlex
import signal
import socket
import subprocess
import sys
import threading
import time
from collections import deque
from pathlib import Path
from urllib.parse import urlsplit

from ..shell import kill_tree, read_text, spawn_shell
from .chrome import BrowserError

FILES = (".minicoder/launch.json", ".claude/launch.json")
READY = 60  # seconds for a server to say where it is. The first build can take long
MAX_LOG = 400  # lines
_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_NUMBER = re.compile(r"(?<![\w.])(\d{4,5})(?![\w.])")  # what may be a port in a command
_ADDRESS = re.compile(r"https?://(?:localhost|127\.0\.0\.1|0\.0\.0\.0|\[::1?\])(?::(\d+))?(?:/[^\s'\"<>()]*)?")
# kills the server if we are gone without having said so: then its stdin ends
_WATCH = """\
import os, signal, sys
said = sys.stdin.read()
if not said:
    try: os.killpg(int(sys.argv[1]), signal.SIGKILL)
    except OSError: pass
"""


class Server:
    def __init__(self, command: str, cwd: str, port: int | None, env: dict[str, str]):
        self.command, self.cwd, self.port = command, cwd, port
        self.asked, self.instead_of = command, None  # before it got another port, see elsewhere()
        self.replaced: str | None = None  # the address of the one before, which had to end for this one
        self.url: str | None = None
        self.stopped = False  # by us
        self.lines: deque[str] = deque(maxlen=MAX_LOG)
        taken = port is not None and listens(port)
        if taken:
            raise BrowserError(f"port {port} is in use by another program. If that is the server you need, open http://localhost:{port} directly")
        self._found = threading.Event()
        # unbuffered, or Python says where it is only at the end
        environment = {k: v for k, v in os.environ.items() if not k.startswith("MINICODER_")} | {"PYTHONUNBUFFERED": "1", "BROWSER": "none"}
        if port is not None:
            environment["PORT"] = str(port)
        try:
            self._process = spawn_shell(command, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                        env=environment | env)
        except OSError as e:
            raise BrowserError(f"cannot run {command}: {e}") from e
        self._watcher = None
        if os.name != "nt":
            self._watcher = subprocess.Popen([sys.executable, "-I", "-c", _WATCH, str(self._process.pid)], stdin=subprocess.PIPE,
                                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        threading.Thread(target=self._read, name="server", daemon=True).start()

    @property
    def running(self) -> bool:
        return self._process.poll() is None

    def _read(self) -> None:
        with contextlib.suppress(OSError, ValueError):
            for raw in self._process.stdout:
                line = _ANSI.sub("", read_text(raw)).rstrip()
                self.lines.append(line[:2000])
                if self.url is None and (found := _ADDRESS.search(line)):
                    self.url = re.sub(r"//(0\.0\.0\.0|\[::\])", "//localhost", found[0]).rstrip(".,;")
                    self._found.set()
        self._found.set()

    def wait(self, longest: float = READY, stop=lambda: False) -> None:
        """Until it answers. Raises BrowserError if it ends before."""
        end = time.monotonic() + longest
        while time.monotonic() < end and not stop():
            if not self.running:
                raise BrowserError(f"the server has ended (exit code {self._process.returncode}):\n{self.tail(40)}")
            port = self.port
            if self.url is not None:
                port = port_of(self.url)
            if port is not None and listens(port):
                self.url = self.url or f"http://localhost:{port}/"
                return
            time.sleep(0.1)
        raise BrowserError(f"the server does not say yet where it can be reached:\n{self.tail(20)}\n"
                           "Look at its log again in a moment, or start it with a port")

    def tail(self, lines: int) -> str:
        return "\n".join(list(self.lines)[-lines:]) or "(it has said nothing)"

    def stop(self) -> None:
        self.stopped = True
        if self._watcher is not None:
            with contextlib.suppress(OSError, ValueError):  # ValueError: stopped before
                self._watcher.stdin.write(b"done")
                self._watcher.stdin.close()
        if self.running and os.name != "nt":
            with contextlib.suppress(ProcessLookupError):
                os.killpg(self._process.pid, signal.SIGTERM)
            with contextlib.suppress(subprocess.TimeoutExpired):
                self._process.wait(2)
        kill_tree(self._process)
        if os.name != "nt":
            with contextlib.suppress(OSError):  # what the shell has left behind
                os.killpg(self._process.pid, signal.SIGKILL)
        self._process.wait()
        if self._watcher is not None:
            self._watcher.wait()

    def state(self) -> dict:
        return {"command": self.command, "url": self.url, "running": self.running}


def port_of(url: str) -> int:
    return urlsplit(url).port or (443 if url.startswith("https") else 80)


def elsewhere(command: str, port: int | None) -> tuple[str, int | None, int | None]:
    """The command with a free port in place of one that another program uses, and which one that was. Models nearly always begin with 8000: the error
    cost them a step, and now and then they opened what somebody else shows there. Only if the command itself names the port."""
    for number in dict.fromkeys(n for n in (port, *map(int, _NUMBER.findall(command))) if n is not None and 1024 <= n < 65536):
        named = re.compile(rf"(?<![\w.]){number}(?![\w.])")
        if named.search(command) and listens(number):
            with socket.socket() as s:
                s.bind(("127.0.0.1", 0))
                free = s.getsockname()[1]
            return named.sub(str(free), command), free if port in (number, None) else port, number
    return command, port, None


def listens(port: int) -> bool:
    for family, host in ((socket.AF_INET, "127.0.0.1"), (socket.AF_INET6, "::1")):
        with contextlib.suppress(OSError), socket.socket(family) as s:
            s.settimeout(0.5)
            if s.connect_ex((host, port)) == 0:
                return True
    return False


# -- what there is to start ----------------------------------------------------------------


def options(project: str) -> list[dict]:
    """[{name, command, port, cwd, env}]. Nothing is run to find out."""
    root = Path(project)
    if (file := config_file(project)) is not None:
        return _configured(root, file)
    return [{"port": None, "cwd": str(folder), "env": {}, **o} for folder in _folders(root) for o in _usual(folder, root)][:8]


def config_file(project: str) -> Path | None:
    """The file of the project that says which servers there are. None: there is no usable one."""
    root = Path(project)
    return next((root / name for name in FILES if _configured(root, root / name)), None)


def _configured(root: Path, file: Path) -> list[dict]:
    try:
        entries = json.loads(file.read_text(encoding="utf-8"))["configurations"]
    except (OSError, ValueError, KeyError, TypeError):
        return []
    found = []
    for e in entries if isinstance(entries, list) else []:
        if not isinstance(e, dict) or not isinstance(e.get("name"), str):
            continue
        args = [a for a in e.get("runtimeArgs") or [] if isinstance(a, str)]
        command = e.get("command") or (shlex.join([e["runtimeExecutable"], *args]) if isinstance(e.get("runtimeExecutable"), str) else None)
        cwd = Path(os.path.realpath(root / str(e.get("cwd") or ".")))
        if not isinstance(command, str) or not cwd.is_relative_to(os.path.realpath(root)) or not cwd.is_dir():
            continue
        env = {k: str(v) for k, v in (e.get("env") or {}).items()} if isinstance(e.get("env"), dict) else {}
        found.append({"name": e["name"][:80], "command": command, "port": e["port"] if type(e.get("port")) is int else None, "cwd": str(cwd), "env": env})
    return found


def _folders(root: Path) -> list[Path]:
    """The project, and what is one level below: frontend/, web/ and so on."""
    with contextlib.suppress(OSError):
        below = sorted(p for p in root.iterdir() if p.is_dir() and not p.is_symlink() and not p.name.startswith((".", "_")) and p.name != "node_modules")
        return [root, *(p for p in below[:50] if (p / "package.json").is_file() or (p / "manage.py").is_file())]
    return [root]


def _usual(folder: Path, root: Path) -> list[dict]:
    found, where = [], "" if folder == root else f"{folder.name}: "
    with contextlib.suppress(OSError, ValueError, TypeError, AttributeError):
        scripts = json.loads((folder / "package.json").read_text(encoding="utf-8")).get("scripts") or {}
        manager = next((m for m, lock in (("pnpm", "pnpm-lock.yaml"), ("yarn", "yarn.lock"), ("bun", "bun.lock"), ("bun", "bun.lockb")) if (folder / lock).exists()), "npm")
        found += [{"name": f"{where}{s}", "command": f"{manager} run {s}"} for s in ("dev", "start", "serve", "preview") if isinstance(scripts.get(s), str)]
    if (folder / "manage.py").is_file():
        found.append({"name": f"{where}Django", "command": "python3 manage.py runserver"})
    if not found and (folder / "index.html").is_file():
        # 0: any that is free, and it says which
        found.append({"name": f"{where}静态网页", "command": "python3 -m http.server 0 --bind 127.0.0.1"})
    return found


class Servers:
    """One for each conversation."""

    def __init__(self, on_change=lambda: None):
        self._changed = on_change
        self._servers: dict[str, Server] = {}
        self._lock = threading.Lock()

    def start(self, owner: str, command: str, cwd: str, port: int | None = None, env: dict[str, str] | None = None, move: bool = False) -> Server:
        """Returns once it answers. One that runs already with the same command stays. move: to another port if this one is taken."""
        with self._lock:
            old = self._servers.get(owner)
            if old is None or not old.running or (old.asked, old.cwd) != (command, cwd):
                ended = old.url if old is not None and old.running and old.asked != command else None
                if old is not None:
                    old.stop()
                asked, taken = command, None
                if move:
                    command, port, taken = elsewhere(command, port)
                old = self._servers[owner] = Server(command, cwd, port, env or {})
                old.asked, old.instead_of, old.replaced = asked, taken, ended
                threading.Thread(target=self._mourn, args=(old,), daemon=True).start()
        self._changed()
        try:
            old.wait(stop=lambda: old.stopped)
        finally:
            self._changed()
        return old

    def _mourn(self, server: Server) -> None:
        server._process.wait()
        self._changed()

    def get(self, owner: str) -> Server | None:
        return self._servers.get(owner)

    def stop(self, owner: str) -> bool:
        with self._lock:
            server = self._servers.pop(owner, None)
        if server is None:
            return False
        server.stop()
        self._changed()
        return True

    def close(self) -> None:
        for owner in list(self._servers):
            self.stop(owner)
