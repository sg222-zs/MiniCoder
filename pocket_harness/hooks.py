"""User shell hooks at five points of a turn, distilled from Claude Code's hooks.

Definitions live in ~/.minicoder/hooks.json:

    {"PreToolUse":  [{"matcher": "bash", "command": "..."}],
     "PostToolUse": [{"matcher": "edit_file|write_file", "timeout": 30,
                      "command": "ruff check \"$MINICODER_FILE\" >&2 || exit 2"}]}

    SessionStart       before the first request of a conversation   may add something for the model to know
    UserPromptSubmit   before the model gets a message of the user   the same, or refuse the message
    PreToolUse         before a call                                 may refuse it
    PostToolUse        after a call                                  may say something about it, like the errors of a linter
    Stop               when the model has answered                   may send it on, at most MAX_GOES_ON times

Each hook is a shell command fed the event as JSON on stdin; the file that a call is about,
if any, is in $MINICODER_FILE as well. The matcher is one tool name, several with | between
them, or "*". With exit code 2 a hook speaks, on stderr: it refuses, tells or sends on, whatever
the event allows. A hook that errors or hangs is skipped with a warning: hooks assist the
loop, they never get to kill it.

Plugins bring hooks, too (plugins.py), written for Claude Code or for the open standard
agent-plugins.org. Those say it in JSON on stdout, and Claude Code's know the tools under
other names. So each hook has a `dialect`.
"""

import contextlib
import fnmatch
import json
import logging
import os
import re
import subprocess
import tempfile
from collections.abc import Iterator
from pathlib import Path

from .outputs import fit
from .shell import run_shell

log = logging.getLogger(__name__)

HOOKS_FILE = Path.home() / ".minicoder" / "hooks.json"
EVENTS = ("SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse", "Stop")
TIMEOUT = 10  # seconds, unless the hook has its own; a hung hook must not hang the agent
MOST = 6_000  # characters of what a hook says
MAX_GOES_ON = 8  # times in a turn that Stop hooks may send the model on

# what our tools are called in Claude Code: the names and most arguments are the same thing
CLAUDE_NAMES = {"bash": "Bash", "read_file": "Read", "write_file": "Write", "edit_file": "Edit", "grep": "Grep", "glob": "Glob",
                "web_fetch": "WebFetch", "web_search": "WebSearch", "agent": "Agent", "todo_write": "TodoWrite", "ask_user": "AskUserQuestion"}


class Hooks:
    """Shell commands at the points of a turn. more: those of plugins, {event: [hook, ...]}"""

    def __init__(self, pre: list[dict] = (), post: list[dict] = (), more: dict[str, list[dict]] | None = None, session_id: str = ""):
        self.hooks = {event: list((more or {}).get(event, ())) for event in EVENTS}
        self.hooks["PreToolUse"][:0], self.hooks["PostToolUse"][:0] = pre, post
        self.session_id = session_id
        self._file: tuple[Path, tuple | None] | None = None  # the user's own, as it was when it was read, see refresh()
        self.on_problem = None  # (text) -> None, for the user: a hook that fails does nothing, and nobody would notice
        self._failed: set[str] = set()  # those that the user has heard of
        self._before: dict[str, str] = {}  # call -> what hooks have said before it without refusing it

    def refresh(self) -> None:
        """At the beginning of a turn: what the user, or the model for them, has changed in hooks.json holds at once."""
        if self._file is None or _signature(self._file[0]) == self._file[1]:
            return
        fresh = load_hooks(self._file[0])
        for event, hooks in self.hooks.items():
            hooks[:] = [*fresh.hooks[event], *(h for h in hooks if "env" in h)]  # those of plugins have one, see plugins.py
        self._file = fresh._file

    def __bool__(self):
        return any(self.hooks.values())

    def run_pre(self, tool_name: str, tool_input: dict, call_id: str = "") -> str | None:
        """Before a call. A string refuses it and is what the model gets as the result; None means carry on.
        What a hook only wants to add, like a warning, comes with the result."""
        told = []
        for hook in self.hooks["PreToolUse"]:
            refused, text = self._fire("PreToolUse", hook, tool_name=tool_name, tool_input=tool_input, tool_use_id=call_id)
            if refused:
                return "Blocked by hook: " + refused
            told.append(text)
        if any(told):
            self._before[call_id] = "\n".join(filter(None, told))
        return None

    def run_post(self, tool_name: str, tool_input: dict, result: str, call_id: str = "") -> str:
        """After a call. It is done, so nobody can refuse it: what the hooks have to say about it. Mostly nothing."""
        after = self._told("PostToolUse", tool_name=tool_name, tool_input=tool_input, tool_response=result, tool_use_id=call_id)
        return "\n".join(filter(None, (self._before.pop(call_id, ""), after)))

    def run_start(self) -> str:
        """Once, before the first request of a conversation: what the model should know."""
        return self._told("SessionStart", source="startup")

    def run_prompt(self, prompt: str) -> tuple[str, str]:
        """(why the message does not reach the model, or "", what the model should know besides it)"""
        told = []
        for hook in self.hooks["UserPromptSubmit"]:
            refused, text = self._fire("UserPromptSubmit", hook, prompt=prompt)
            if refused:
                return refused, ""
            told.append(text)
        return "", fit("\n".join(filter(None, told)), MOST)

    def run_stop(self, again: bool, messages: list[dict] = ()) -> str:
        """The model has answered. A string sends it on. again: it did this work because a hook had sent it on before.
        messages: the conversation, which hooks of Claude Code expect as a file."""
        if not self.hooks["Stop"]:
            return ""
        with tempfile.TemporaryDirectory(prefix="pocket-harness-hook-", ignore_cleanup_errors=True) as folder:
            file = Path(folder) / "transcript.jsonl"
            file.write_text("".join(_transcript(messages)), encoding="utf-8")
            last = next((m["content"] for m in reversed(messages) if m["role"] == "assistant" and isinstance(m.get("content"), str)), "")
            found = [self._fire("Stop", hook, stop_hook_active=again, continuation_active=again, transcript_path=str(file),
                                last_assistant_message=last)[0] for hook in self.hooks["Stop"]]
        return fit("\n".join(filter(None, found)), MOST)

    def _told(self, event: str, **fields) -> str:
        said = [" ".join(filter(None, self._fire(event, hook, **fields))) for hook in self.hooks[event]]
        return fit("\n".join(filter(None, said)), MOST)

    def _fire(self, event: str, hook: dict, **fields) -> tuple[str, str]:
        """(what it says with authority: a refusal, or what is wrong, what it adds). Both empty if it is
        for another tool, has nothing to say, or failed."""
        claude = hook.get("dialect") == "claude"
        name = fields.get("tool_name", "")
        shown = CLAUDE_NAMES.get(name, name) if claude else name
        if name and not _matches(hook, shown, fields["tool_input"]):
            return "", ""
        file = fields.get("tool_input", {}).get("file_path")
        payload = {"hook_event_name": event, "session_id": self.session_id or "none", "cwd": os.getcwd(), **fields}
        if name:
            payload["tool_name"] = shown
        if hook.get("dialect") == "portable":  # it has names of its own, and no more fields than it says
            for ours, theirs in (("tool_response", "tool_result"), ("source", None), ("transcript_path", None), ("last_assistant_message", None), ("stop_hook_active", None)):
                if ours in payload and (value := payload.pop(ours)) is not None and theirs:
                    payload[theirs] = value
        env = {**os.environ, "CLAUDE_PROJECT_DIR": os.getcwd(), **hook.get("env", {}),
               "MINICODER_FILE": os.path.abspath(os.path.expanduser(file)) if isinstance(file, str) else ""}
        options = {"input": json.dumps(payload), "capture_output": True, "text": True, "encoding": "utf-8", "errors": "replace",
                   "env": env, "cwd": hook.get("cwd"), "timeout": hook.get("timeout", TIMEOUT)}
        command = hook["command"]
        try:
            done = run_shell(command, check=False, **options) if isinstance(command, str) else subprocess.run(command, check=False, **options)
        except (subprocess.TimeoutExpired, OSError) as e:
            log.warning("hook skipped (%s): %s", e.__class__.__name__, command)
            return self._problem(command, "it took too long" if isinstance(e, subprocess.TimeoutExpired) else str(e))
        if done.returncode == 2 and hook.get("dialect") != "portable":
            return done.stderr.strip() or ("" if event in ("PostToolUse", "SessionStart") else "no reason given"), ""
        if done.returncode != 0:
            log.warning("hook exited %d, skipped: %s", done.returncode, command)
            return self._problem(command, done.stderr.strip()[-300:] or f"exit code {done.returncode}")
        return _answer(event, done.stdout, hook.get("dialect"))

    def _problem(self, command, why: str) -> tuple[str, str]:
        text = command if isinstance(command, str) else " ".join(command)
        if self.on_problem is not None and text not in self._failed:
            self._failed.add(text)
            self.on_problem(f"A hook does not work, so it was left out: {text[:200]}\n{why}")
        return "", ""


def _matches(hook: dict, name: str, arguments: dict) -> bool:
    matcher = hook.get("matcher") or ""
    if hook.get("dialect") == "claude":
        try:
            fits = matcher in ("", "*") or re.fullmatch(matcher, name) is not None
        except re.error:
            fits = False
        if fits and (only := re.fullmatch(r"(\w+)\((.*)\)", hook.get("if") or "")):  # "Bash(git *)"
            what = arguments.get("command") or arguments.get("file_path") or ""
            fits = only[1] == name and fnmatch.fnmatchcase(str(what), only[2].replace(":*", "*"))
        return fits
    return matcher in ("", "*") or name in matcher.split("|")


def _transcript(messages) -> Iterator[str]:
    """The conversation as Claude Code keeps it: a line of JSON for each message, without spaces, since hooks look for it with grep."""
    for m in messages:
        if m["role"] in ("user", "assistant") and isinstance(m.get("content"), str) and m["content"]:
            yield json.dumps({"type": m["role"], "message": {"role": m["role"], "content": [{"type": "text", "text": m["content"]}]}},
                             ensure_ascii=False, separators=(",", ":")) + "\n"


def _answer(event: str, stdout: str, dialect: str | None) -> tuple[str, str]:
    """What a hook that ended well says on stdout. Text that is no JSON counts only where Claude Code takes it."""
    text = stdout.strip()
    try:
        found = json.loads(text) if text.startswith("{") else None
    except ValueError:
        found = None
        with contextlib.suppress(ValueError):  # several objects, a line for each: what the hook reports about itself is among them
            found = {k: v for line in text.splitlines() for k, v in dict(json.loads(line)).items()}
    if not isinstance(found, dict):
        return "", text if text and dialect == "claude" and event in ("SessionStart", "UserPromptSubmit") else ""
    special = found.get("hookSpecificOutput") if isinstance(found.get("hookSpecificOutput"), dict) else {}
    shown = found.get("systemMessage") or ""  # meant for the user there. Here the model gets it, and heeds it
    adds = found.get("additional_context") or special.get("additionalContext") or found.get("additionalContext") or shown
    reason = found.get("reason") or special.get("permissionDecisionReason") or shown or "no reason given"
    # "allow" is not taken: what needs the user's consent still asks for it
    speaks = found.get("decision") in ("deny", "block", "continue") or special.get("permissionDecision") == "deny"
    return (str(reason) if speaks else ""), str(adds)


def load_hooks(path: Path = HOOKS_FILE, more: dict[str, list[dict]] | None = None, session_id: str = "") -> Hooks:
    """Read hooks.json. A missing file means no hooks; a broken one gets one
    clear warning and is otherwise ignored. more: those of plugins, which come after the user's own."""
    signature = _signature(path)  # before reading: if it changes meanwhile, it is read again
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        data = {}
    except (json.JSONDecodeError, OSError) as e:
        log.warning("ignoring %s: %s", path, e)
        data = {}
    own = {event: [h for h in data.get(event, []) if h.get("command")] for event in EVENTS}
    made = Hooks(more={event: own[event] + list((more or {}).get(event, ())) for event in EVENTS}, session_id=session_id)
    made._file = path, signature
    return made


def _signature(path: Path) -> tuple | None:
    try:
        found = path.stat()
    except OSError:
        return None
    return found.st_mtime_ns, found.st_size, found.st_ino
