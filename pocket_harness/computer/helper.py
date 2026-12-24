"""Helper: the way to the process that has the desktop (server.py). And the programs of the menu.

Xlib and AT-SPI are C libraries, and some of their errors end the process. So they get one of their own: if
it dies, the conversation goes on, and the next action starts another. One JSON object on each line, both ways:

    {"method": "act", "action": "click", "window": 123, "x": 500, "y": 20}   ->   {"result": {...}} or {"error": "..."}
"""

import configparser
import functools
import json
import os
import re
import shlex
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path

from . import ComputerError

NO_CONSOLE = getattr(subprocess, "CREATE_NO_WINDOW", 0)  # Windows would show one
SCHEMES = {"http", "https", "ftp", "mailto", "webcal", "magnet", "man", "info", "help", "ghelp", "apt", "tel", "chrome"}  # nobody calls a program that
TIMEOUT = 200  # seconds. Waiting for an answer takes up to 120 of them


class Helper:
    """The way to the process. It starts with the first call."""

    def __init__(self):
        self._proc: subprocess.Popen | None = None
        self._lock = threading.Lock()

    def ask(self, method: str, **arguments) -> dict:
        with self._lock:
            if self._proc is None or self._proc.poll() is not None:
                root = str(Path(__file__).resolve().parents[2])
                package = __package__
                self._proc = subprocess.Popen(
                    [sys.executable, "-c", f"import sys; sys.path.insert(0, sys.argv[1]); from {package}.server import serve; serve()", root],
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8", start_new_session=True, creationflags=NO_CONSOLE)
            proc = self._proc
            timer = threading.Timer(TIMEOUT, proc.kill)
            timer.start()
            try:
                proc.stdin.write(json.dumps({"method": method, **arguments}) + "\n")
                proc.stdin.flush()
                line = proc.stdout.readline()
            except (OSError, ValueError):
                line = ""
            finally:
                timer.cancel()
            if not line:
                self._proc = None
                raise ComputerError("the connection to the desktop broke during this. Look at the window before you try again")
        answer = json.loads(line)
        if "error" in answer:
            raise ComputerError(answer["error"])
        return answer["result"]

    def close(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            self._proc.stdin.close()  # it parks the pointer and ends
            try:
                self._proc.wait(2)
            except subprocess.TimeoutExpired:
                self._proc.kill()


START_MENU = r"""[Console]::OutputEncoding = [Text.Encoding]::UTF8; $links = New-Object -ComObject WScript.Shell; $exe = @{}
Get-ChildItem "$env:APPDATA\Microsoft\Windows\Start Menu", "$env:ProgramData\Microsoft\Windows\Start Menu" -Recurse -Filter *.lnk -ErrorAction SilentlyContinue |
  ForEach-Object { $to = $links.CreateShortcut($_.FullName).TargetPath; if ($to) { $exe[$_.BaseName] = $to } }
ConvertTo-Json -Compress @(Get-StartApps | ForEach-Object { @{ name = $_.Name; id = $_.AppID; exe = "$($exe[$_.Name])" } })"""


@functools.lru_cache(maxsize=1)
def _start_menu(_when: int) -> list[dict]:
    """[{"name", "id", "exe"}] of the start menu of Windows, with the programs of the Store. PowerShell knows it, and takes a second."""
    done = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", START_MENU], capture_output=True, encoding="utf-8", errors="replace", timeout=30,
                          creationflags=NO_CONSOLE, check=False)
    try:
        found = json.loads(done.stdout)
    except ValueError as e:
        raise ComputerError("the start menu could not be read") from e
    return found if isinstance(found, list) else [found]


def _windows_programs() -> Iterator[tuple[dict, set[str]]]:
    menu = _start_menu(int(time.monotonic() // 600))  # again after ten minutes
    mains = {}  # a package of the Store can have several programs, and goes by the name of the main one: that of Codex has ChatGPT and Skydive
    for one in menu:
        package, _, part = one["id"].partition("!")
        if part and (package not in mains or part == "App"):
            mains[package] = one["id"]
    for one in menu:
        name, id, exe = one["name"], one["id"], one["exe"] or (one["id"] if one["id"].lower().endswith(".exe") else "")
        if name.lower().startswith(("uninstall", "卸载")) or id.lower().endswith((".url", ".txt", ".chm", ".html", ".pdf")) or id.startswith("http"):
            continue
        stem = exe.replace("/", "\\").rsplit("\\", 1)[-1].rsplit(".", 1)[0]
        inside = id.split("!")[0].rsplit("_", 1)[0]  # Microsoft.WindowsCalculator_8wekyb3d8bbwe!App
        other = _also(name, inside.rsplit(".", 1)[-1]) if mains.get(id.split("!")[0]) == id and not inside.lower().startswith(("microsoft", "windows.")) else {}
        yield {"name": name, "id": id, "app": stem or inside, **other}, {n.casefold() for n in (name, stem, inside, *other.values()) if n}


def _also(name: str, other: str) -> dict:
    """{"also": the other name} if the first does not say it: the program Codex is ChatGPT in the menu, on Windows and on Linux."""
    bare = [re.sub(r"[\W_]", "", n).casefold() for n in (name, other)]
    return {"also": other} if all(bare) and bare[1] not in ("app", "desktop", "windows") and bare[0] not in bare[1] and bare[1] not in bare[0] else {}


def programs() -> Iterator[tuple[dict, set[str]]]:
    """({"name", "command" or for Windows "id", "app"}, all its names in small letters) of each entry of the menu. The user's own come first."""
    if sys.platform == "win32":
        yield from _windows_programs()
        return
    language = (os.environ.get("LC_ALL") or os.environ.get("LC_MESSAGES") or os.environ.get("LANG") or "").split(".")[0]
    # only the user's language: "Calculator" is the computer in Romanian
    keys = [f"{key}{of}" for key in ("Name", "GenericName") for of in ("", f"[{language}]", f"[{language.split('_')[0]}]")]
    data = [os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local/share"), *(os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share").split(":")]
    for folder in dict.fromkeys(data):
        for file in sorted(Path(folder, "applications").glob("*.desktop")):
            parser = configparser.RawConfigParser(strict=False, interpolation=None)
            parser.optionxform = str
            try:
                parser.read(file, encoding="utf-8")
                entry = parser["Desktop Entry"]
                command = [part for part in shlex.split(entry.get("Exec", "")) if not part.startswith("%")]
            except (configparser.Error, KeyError, ValueError, OSError):
                continue
            if not command or "true" in (entry.get("Hidden"), entry.get("NoDisplay"), entry.get("Terminal")) or entry.get("Type", "Application") != "Application":
                continue
            program, title = Path(command[0]).name, entry.get("Name", file.stem)
            names = {entry[key].casefold() for key in keys if key in entry}
            schemes = set(re.findall(r"x-scheme-handler/([a-z][a-z0-9-]*)(?:;|$)", entry.get("MimeType", ""))) - SCHEMES  # links that it opens, like codex://
            other = _also(title, schemes.pop()) if len(schemes) == 1 else {}
            yield {"name": title, "command": command, "app": entry.get("StartupWMClass") or program, **other}, names | {
                file.stem.casefold(), program.casefold(), *other.values()}


def find_program(name: str) -> dict:
    """The entry of the menu with this name, file or command."""
    wanted, near, all_names = re.sub(r"\s*\(also .*\)$", "", name.strip()).casefold(), {}, set()  # as action=apps lists it
    for found, names in programs():
        if wanted in names:
            return found
        all_names.add(found["name"])
        if any(wanted in n for n in names):
            near.setdefault(found["name"], found)
    if len(near) == 1:
        return next(iter(near.values()))
    raise ComputerError(f"there is no program {name!r} in the menu. " + (f"Do you mean: {', '.join(sorted(near)[:15])}?" if near else
                                                                         f"There are: {', '.join(sorted(all_names)[:120])}"))
