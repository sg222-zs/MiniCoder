"""Shell command execution.

Claude Code's BashTool is 1,143 lines. This is the distilled version:
- Output capture: of a long one the head and the tail, and a file with all of it
- Timeout support
- Working directory tracking (cd awareness)

It refuses nothing by itself. Who decides about a command is the sandbox, the user or the
reviewer, see permissions.py. A list of forbidden words was here once: it stopped
`rm -rf node_modules`, and anybody could spell a way around it.
"""

import os
import re
import subprocess
import threading
import xml.etree.ElementTree as ET
from collections.abc import Callable
from typing import ClassVar

from ..attachments import ToolResult, failed
from ..outputs import fit
from ..sandbox import HostRunner, Runner, SandboxError
from .base import Tool

# Track cwd across commands (Claude Code does this too). Thread-local, so that
# when the agent executes tools in parallel two bash calls never race on one
# shared global: each worker thread carries its own cwd.
_local = threading.local()


def get_tracked_cwd() -> str | None:
    """The cwd tracked for this thread, if any."""
    return getattr(_local, "cwd", None)


def set_tracked_cwd(path: str | None) -> None:
    """Set the tracked cwd for this thread (session handoff at pool edges)."""
    if path is None:
        if hasattr(_local, "cwd"):
            del _local.cwd
    else:
        _local.cwd = path

OUTSIDE_PARAMETER = {
    "type": "boolean",
    "description": "Run outside the sandbox. This has to be approved first, so only for commands that cannot work inside it",
}

# how a command that met the sandbox's boundary usually fails (POSIX + Windows/MXC)
_BOUNDARY_SIGNS = re.compile(
    r"Read-only file system|EROFS|Operation not permitted|Permission denied|Network is unreachable|resolve host|"
    r"name resolution|nodename nor servname|EAI_AGAIN|ENOTFOUND|Cannot connect to the Docker daemon|"
    r"Access is denied|UnauthorizedAccessException|访问被拒绝|Errno 11001|getaddrinfo failed|"
    r"No such host is known|NewConnectionError|NameResolutionError|Failed to establish a new connection",
    re.IGNORECASE,
)


class BashTool(Tool):
    name = "bash"
    description = (
        "Execute a shell command. Returns stdout, stderr, and exit code. "
        "Use this for running tests, installing packages, git operations, etc."
    )
    parameters: ClassVar[dict] = {
        "type": "object",
        "properties": {
            "command": {
                "type": "string",
                "description": "The shell command to run",
            },
            "timeout": {
                "type": "integer",
                "description": "Timeout in seconds (default 120)",
            },
        },
        "required": ["command"],
    }

    def __init__(
        self, runner: Runner | None = None, outside: Runner | None = None,
        confined: Callable[[bool], bool] | None = None, manager=None,
    ):
        """outside: where a command goes that leaves the sandbox `runner`; None
        if none may. confined(outside_sandbox) decides it, see Permission.
        manager: a BackgroundManager. With one, a command writes to a log as it runs,
        which the page shows, and the user can stop it or move it to the background."""
        self.manager = manager
        # HostRunner reproduces the original behavior. Subagents copy.copy
        # this tool, so they share the runner (and its container).
        self.runner = runner or HostRunner()
        self.outside = outside
        self.confined = confined or (lambda outside_sandbox: not outside_sandbox)
        note = getattr(self.runner, "description_note", "")
        if note:
            self.description = type(self).description + note
        if outside is not None:
            outside_param = dict(OUTSIDE_PARAMETER)
            if getattr(self.runner, "name", "") == "MXC":
                outside_param["description"] = (
                    "Run outside the MXC sandbox on the host in Git Bash (use POSIX bash syntax, NOT PowerShell). "
                    "Requires approval/review, so only use for commands that need network or host access."
                )
            properties = {**self.parameters["properties"], "outside_sandbox": outside_param}
            self.parameters = {**self.parameters, "properties": properties}

    def _runner_for(self, outside_sandbox: bool) -> Runner:
        return self.runner if self.outside is None or self.confined(outside_sandbox) else self.outside

    def execute(self, command: str, timeout: int = 120, outside_sandbox: bool = False) -> str:
        # use this thread's own tracked working directory
        cwd = get_tracked_cwd() or os.getcwd()

        try:
            runner = self._runner_for(outside_sandbox)
            if self.manager is not None:
                return self._watched(command, cwd, timeout, runner)
            proc = runner.run(command, cwd=cwd, timeout=timeout)
            out = proc.stdout
            if proc.stderr:
                out += f"\n[stderr]\n{proc.stderr}"
            return self._result(command, cwd, runner, out, proc.returncode)
        except subprocess.TimeoutExpired:
            return failed(f"Error: timed out after {timeout}s")
        except SandboxError as e:
            # never retried on the host: the sandbox fails closed. A directory
            # it does not have would fail every later command as well
            set_tracked_cwd(os.getcwd())
            return failed(f"Error: sandbox: {e}. The next command starts in {os.getcwd()}.", error_kind="sandbox")
        except Exception as e:  # noqa: BLE001
            # anything else from the OS (spawn failure etc.) also comes back as text
            return failed(f"Error running command: {e}")

    def _watched(self, command: str, cwd: str, timeout: int, runner: Runner) -> str:
        """Through the task list, with its output in a file as it comes. Ends when the
        command does, or when the user moves it to the background."""
        task = self.manager.start(command, cwd, timeout, runner, foreground=True)
        track = getattr(runner, "track", None)  # so that stopping the turn stops it
        untrack = track(task.kill) if track is not None else None
        try:
            moved = self.manager.wait_foreground(task)
        except BaseException:  # the turn stops: never leave it running, nor in the list
            task.kill()
            self.manager.forget(task)
            raise
        finally:
            if untrack is not None:
                untrack()
        if moved:
            return ToolResult(
                f"The user moved this command to the background as task {task.id}. Its result will be sent to you "
                "automatically when it ends: do not sleep or poll for it. Continue with work that does not depend "
                f"on it, or end your turn if there is none. Output so far: {task.log}", background_id=task.id)
        self.manager.forget(task)
        if getattr(runner, "stopped", False):
            raise KeyboardInterrupt  # the turn was stopped, as InterruptibleRunner.run does
        out = _read(task.log)
        if task.status == "timed out":
            return failed(f"Error: timed out after {timeout}s" + (f". Output until then:\n{fit(out, 9_000)}" if out.strip() else ""))
        if task.status == "stopped by the user":
            return failed((fit(out, 9_000) + "\n" if out.strip() else "") + "[stopped by the user]")
        return self._result(command, cwd, runner, out, task.proc.returncode)

    def _result(self, command: str, cwd: str, runner: Runner, out: str, returncode: int) -> str:
        # track cd commands so next command runs in the right place
        if returncode == 0:
            _update_cwd(command, cwd)
        if "#< CLIXML" in out:
            out = _decode_clixml(out)
        # a pipe hides the exit code: `pip install x | tail` succeeds
        sandbox_blocked = (
            self.outside is not None
            and runner is self.runner
            and (returncode != 0 or "|" in command)
            and _BOUNDARY_SIGNS.search(out) is not None
        )
        if sandbox_blocked:
            hint = (
                "\n[This ran in the MXC sandbox. If it failed due to network/filesystem limits, "
                "call it again with outside_sandbox=true using Git Bash syntax (or use delete_file for workspace deletions).]"
                if getattr(self.runner, "name", "") == "MXC"
                else "\n[This ran in the sandbox. If that is why it failed, call it again with outside_sandbox=true.]"
            )
            out += hint
        if returncode != 0:
            out += getattr(runner, "explain", lambda _: "")(out)
        if runner is self.runner and (hidden := getattr(runner, "hides", lambda _: [])(command)):
            out += f"\n[The sandbox hides {', '.join(hidden)} from commands: that something is missing or empty there says nothing.]"
        if returncode != 0:  # stays last: saved conversations are judged by it, see events.py
            out += f"\n[exit code: {returncode}]"
        if len(out) > 15_000:
            out = fit(out, 9_000)
        out = out.strip() or "(no output)"
        plain = _COLORS.sub("", out)  # the window shows colors, for the model they are noise
        return ToolResult(
            plain, shown=out if plain != out else None,
            status="ok" if returncode == 0 else "error",
            exit_code=returncode,
            error_kind="sandbox" if returncode != 0 and sandbox_blocked else None,
        )

MOST = 8 << 20  # bytes of a log that are read, half from its beginning and half from its end

_CLIXML_BLOCK = re.compile(r"#< CLIXML\r?\n?<Objs\b[^>]*>.*?</Objs>", re.DOTALL)
_NO_WORDS = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|[\W\d_]+")
_COLORS = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
_CLIXML_ESC = re.compile(r"_x([0-9A-Fa-f]{4})_")


def _decode_clixml(text: str) -> str:
    """Turn PowerShell -EncodedCommand CLIXML stderr blocks into plain text."""
    def replace(match: re.Match[str]) -> str:
        raw = match.group(0)
        start = raw.find("<Objs")
        try:
            root = ET.fromstring(raw[start:])
        except ET.ParseError:
            return raw
        lines: list[str] = []
        for elem in root:
            if elem.tag.endswith("}S") or elem.tag == "S":
                if elem.attrib.get("S") == "progress":
                    continue
                val = _CLIXML_ESC.sub(lambda m: chr(int(m.group(1), 16)), elem.text or "")
                lines.append(val)
        return "".join(lines).replace("\r\n", "\n").replace("\r", "\n").strip()

    return _CLIXML_BLOCK.sub(replace, text)


def _read(log) -> str:
    try:
        size = os.path.getsize(log)
        with open(log, "rb") as f:
            data = f.read(MOST)
            if size > MOST:  # what matters is mostly at the end: the summary of a test run, the error of a build
                f.seek(size - MOST // 2)
                data = data[:MOST // 2] + f"\n\n... {size - MOST} bytes left out ...\n\n".encode() + f.read(MOST // 2)
    except OSError as e:
        return f"(output unreadable: {e})"
    text = data.decode("utf-8", "replace").replace("\r\n", "\n")
    return "\n".join(map(_last_frame, text.split("\n"))) if "\r" in text else text


def _last_frame(line: str) -> str:
    """A progress bar writes over its own line, again and again, and only the last state of it says
    anything. It is one if the next frame differs only in numbers and signs: other text stays."""
    frames = [f for f in line.split("\r") if f.strip()]
    words = [_NO_WORDS.sub("", f) for f in frames]
    return "\n".join(f for i, f in enumerate(frames) if i + 1 == len(frames) or words[i] != words[i + 1])


def _split_words(statement: str) -> list[str]:
    """Split one statement into words on unquoted whitespace, stripping the
    quotes. Backslashes are kept verbatim (Windows paths must not lose them,
    so this deliberately does not use shlex's posix escape processing)."""
    words: list[str] = []
    buf: list[str] = []
    quote: str | None = None
    for ch in statement:
        if quote is not None:
            if ch == quote:
                quote = None
            else:
                buf.append(ch)
        elif ch in ("'", '"'):
            quote = ch
        elif ch.isspace():
            if buf:
                words.append("".join(buf))
                buf = []
        else:
            buf.append(ch)
    if buf:
        words.append("".join(buf))
    return words


def _split_statements(command: str) -> list[list[str]]:
    """Split a shell command into per-statement word lists on `&&` and `;`,
    honoring quotes. Words come back dequoted, so `cd "my dir"` arrives as
    ["cd", "my dir"] and a separator inside quotes never splits."""
    statements: list[str] = []
    quote: str | None = None
    start = 0
    i = 0
    while i < len(command):
        ch = command[i]
        if quote is not None:
            if ch == quote:
                quote = None
        elif ch in ("'", '"'):
            quote = ch
        else:
            is_and = command[i : i + 2] == "&&"
            if ch == ";" or is_and:
                statement = command[start:i]
                if statement.strip():
                    statements.append(statement)
                i += 2 if is_and else 1
                start = i
                continue
        i += 1
    tail = command[start:]
    if tail.strip():
        statements.append(tail)
    return [_split_words(statement) for statement in statements]


def _update_cwd(command: str, current_cwd: str):
    """Track directory changes from cd commands, per thread."""
    # walk each cd in a && or ; chain, resolving relative targets against the dir the
    # previous cd landed in (not the original cwd) so `cd a && cd b` ends in a/b.
    # a parenthesized group is a subshell — `( cd a )` never changes this shell's
    # cwd, so scrub those before scanning; a bare `cd` goes home.
    scrubbed = re.sub(r"\([^()]*\)", " ", command)
    running = current_cwd
    changed = False
    for words in _split_statements(scrubbed):
        if words and (words[0] == "cd" or (os.name == "nt" and words[0].lower() == "set-location")):
            target = words[1] if len(words) > 1 else "~"
            new_dir = os.path.normpath(os.path.join(running, os.path.expanduser(target)))
            if os.path.isdir(new_dir):
                running = new_dir
                changed = True
    if changed:
        _local.cwd = running
