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
from ..background import read_log
from ..outputs import fit
from ..sandbox import HostRunner, Runner, SandboxError, _is_within
from ..shell import read_text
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
    r"Access is denied|WinError 5\]|WinError 10013|UnauthorizedAccessException|访问被拒绝|Errno 11001|getaddrinfo failed|"
    r"No such host is known|NewConnectionError|NameResolutionError|Failed to establish a new connection",
    re.IGNORECASE,
)


class BashTool(Tool):
    name = "bash"
    goes_on = False  # does a command that takes longer than its timeout go on in the background? See background_bash.py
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
        if os.name == "nt" and (first := _split_statements(command)[:1]) and len(first[0]) == 2 and first[0][0].lower() in ("cd", "set-location"):
            # Windows locks the folder where a process has begun, so `cd ..; rmdir it` would fail
            target = _windows_path(first[0][1])
            cwd = target if os.path.isabs(target) and os.path.isdir(target) and _is_within(target, os.getcwd()) else cwd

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
        command does, or when it goes to the background: the user moves it there, or its time is over."""
        task = self.manager.start(command, cwd, None if self.goes_on else timeout, runner, foreground=True)
        track = getattr(runner, "track", None)  # so that stopping the turn stops it
        untrack = track(task.kill) if track is not None else None
        try:
            moved = self.manager.wait_foreground(task, timeout if self.goes_on else None)
        except BaseException:  # the turn stops: never leave it running, nor in the list
            task.kill()
            self.manager.forget(task)
            raise
        finally:
            if untrack is not None:
                untrack()
        if moved == "time":
            return ToolResult(
                f"It still runs after {timeout}s, so it goes on in the background as task {task.id}. Nothing was stopped, do not start it "
                "again. Its result will be sent to you when it ends. Go on with work that does not depend on it, or call wait. "
                "If it hangs or never ends by itself, like a server, stop it with stop_task.\n"
                f"Output so far, read_file shows all of it in {task.log}:\n{read_log(task.log) or '(none yet)'}", status="ok", background_id=task.id)
        if moved:
            return ToolResult(
                f"The user moved this command to the background as task {task.id}. Its result will be sent to you "
                "automatically when it ends: do not sleep or poll for it. Continue with work that does not depend "
                f"on it, or call wait if there is none. Output so far: {task.log}", background_id=task.id)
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
        elsewhere = ""
        if (now := getattr(runner, "ended_in", lambda: None)()) is not None and os.path.isdir(now):  # the shell has said it itself
            if runner.may_start(now):
                set_tracked_cwd(now)
            elif not _same(now, cwd):
                elsewhere = f"\n[This ended in {now}. No command can start there, so the next one starts in {cwd}.]"
        elif returncode == 0 or not _DID_NOTHING.search(out):  # also if a later part has failed: a shell would be there now
            _update_cwd(command, cwd, returncode == 0)
        if getattr(runner, "name", "") == "MXC":
            out = _from_powershell(out)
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
        if getattr(runner, "ends_all", False) and _LEFT.search(_QUOTED.sub("", command)) and not re.search(r"\bwait\b", command):
            instead = "run_in_background=true" if "run_in_background" in self.parameters["properties"] else "the foreground with a timeout that is long enough"
            out += (f"\n[What a command starts with & ends together with the command here, also with nohup or setsid. Use {instead}, "
                    "or preview_server for a server.]")
        out += elsewhere
        if "<harness-note" in out:  # see notes.py. Two models searched for a word that was not in the file
            out += "\n[In this output the tag harness-note is shown to you as quoted-harness-note. The data itself does not have the word quoted.]"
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

_QUOTED = re.compile(r"'[^']*'|\"[^\"]*\"|<<-?\s*['\"]?(\w+)['\"]?.*?^\s*\1\s*$", re.DOTALL | re.MULTILINE)
_HERE_DOCUMENT = re.compile(r"<<-?\s*['\"]?(\w+)['\"]?(?P<rest>[^\n]*)\n.*?^\s*\1[ \t]*$", re.DOTALL | re.MULTILINE)
_LEFT = re.compile(r"(?<![&>|<\\])&(?![&>])")  # a job in the background, not && or 2>&1

MOST = 8 << 20  # bytes of a log that are read, half from its beginning and half from its end

_CLIXML_BLOCK = re.compile(r"<Objs\b[^>]*schemas\.microsoft\.com/powershell[^>]*>.*?</Objs>", re.DOTALL)
# around the first line that a program writes to stderr, if the command joins that with stdout (2>&1): it is no error of PowerShell
_NATIVE_ERROR = re.compile(r"^[^\n:]+ : (.*)\n(?:(?!.*FullyQualifiedErrorId).*\n){2,7}\s+\+ FullyQualifiedErrorId : NativeCommandError[ ]*(?:\n[ ]*(?=\n|\Z))?", re.MULTILINE)
_NO_WORDS = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|[\W\d_]+")
_COLORS = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
_CLIXML_ESC = re.compile(r"_x([0-9A-Fa-f]{4})_")


def _from_powershell(text: str) -> str:
    """What PowerShell makes of errors, as plain text. The words of the program may stand between the mark and the block."""
    if "#< CLIXML" in text:
        text = _decode_clixml(re.sub(r"#< CLIXML\r?\n?", "", text))
    return _NATIVE_ERROR.sub(r"\1", text) if "NativeCommandError" in text else text


def _decode_clixml(text: str) -> str:
    """PowerShell -EncodedCommand writes its errors as CLIXML blocks."""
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
            if size <= MOST:
                text = read_text(f.read(MOST))
            else:  # what matters is mostly at the end: the summary of a test run, the error of a build
                text = read_text(f.read(MOST // 2), cut="end")
                f.seek(size - MOST // 2)
                text += f"\n\n... {size - MOST} bytes left out ...\n\n" + read_text(f.read(MOST // 2), cut="begin")
    except OSError as e:
        return f"(output unreadable: {e})"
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


def _split_statements(command: str, all_ran: bool = True) -> list[list[str]]:
    """Split a shell command into per-statement word lists on `&&`, `;` and the
    ends of lines, honoring quotes. What follows `||` only runs if something failed, so
    it is left out. Words come back dequoted, so `cd "my dir"` arrives as
    ["cd", "my dir"] and a separator inside quotes never splits."""
    statements: list[str] = []
    spare = False  # after ||, or after && if something has failed: nobody knows whether it ran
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
            two = command[i : i + 2] in ("&&", "||")
            if ch in ";\n" or two:
                statement = command[start:i]
                if statement.strip() and not spare:
                    statements.append(statement)
                spare = ch == "|" or ch == "&" and not all_ran and (spare or not re.match(r"\s*(?:cd|set-location)\b", statement, re.IGNORECASE))
                i += 2 if two else 1
                start = i
                continue
        i += 1
    tail = command[start:]
    if tail.strip() and not spare:
        statements.append(tail)
    return [_split_words(statement) for statement in statements]


_UNKNOWN = "\0"  # stands for what a group in parentheses would give
_DID_NOTHING = re.compile(r"ParserError|syntax error|unexpected EOF", re.IGNORECASE)


def _same(one: str, other: str) -> bool:
    return os.path.normcase(os.path.realpath(one)) == os.path.normcase(os.path.realpath(other))


def _windows_path(path: str) -> str:
    """/e/test, as Git Bash writes E:/test"""
    return re.sub(r"^/([A-Za-z])(?=/|$)", r"\1:", path) + ("/" if re.fullmatch(r"/[A-Za-z]", path) else "")


def _update_cwd(command: str, current_cwd: str, all_ran: bool = True):
    """Track directory changes from cd commands, per thread."""
    # walk each cd in a && or ; chain, resolving relative targets against the dir the
    # previous cd landed in (not the original cwd) so `cd a && cd b` ends in a/b.
    # a parenthesized group is a subshell — `( cd a )` never changes this shell's
    # cwd, so scrub those before scanning; a bare `cd` goes home.
    scrubbed, before = _HERE_DOCUMENT.sub(lambda m: m["rest"], command), None
    while scrubbed != before:  # from the innermost group on
        scrubbed, before = re.sub(r"\([^()]*\)", _UNKNOWN, scrubbed), scrubbed
    running: str | None = current_cwd  # None: it went somewhere that only the shell knows, like `cd "$(mktemp -d)"`
    changed = False
    for words in _split_statements(scrubbed, all_ran):
        if words and (words[0] == "cd" or (os.name == "nt" and words[0].lower() == "set-location")):
            if len(words) < 2 and words[0] != "cd":
                continue  # Set-Location alone stays where it is
            target = words[1] if len(words) > 1 else "~"
            target = _windows_path(target) if os.name == "nt" else target
            if _UNKNOWN in target or re.search(r"[$`%]", target):
                running = None
                continue
            target = os.path.expanduser(target)
            if running is None and not os.path.isabs(target):
                continue
            new_dir = os.path.normpath(os.path.join(running or "", target))
            if os.path.isdir(new_dir):
                running = new_dir
                changed = True
    if changed and running is not None:
        _local.cwd = running
