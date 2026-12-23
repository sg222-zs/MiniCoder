"""User shell hooks around tool calls, distilled from Claude Code's hooks.

Definitions live in ~/.minicoder/hooks.json:

    {"PreToolUse":  [{"matcher": "bash", "command": "..."}],
     "PostToolUse": [{"matcher": "edit_file|write_file", "timeout": 30,
                      "command": "ruff check \"$MINICODER_FILE\" >&2 || exit 2"}]}

Each hook is a shell command fed the tool call as JSON on stdin; the file that
the call is about, if any, is in $MINICODER_FILE as well. The matcher is one tool
name, several with | between them, or "*". With exit code 2 a hook has something
to say to the model, on stderr: a pre hook vetoes the call and this is the reason,
from a post hook it comes with the result, as the errors that a linter finds in
the file just edited. A hook that errors or hangs is skipped with a warning:
hooks assist the loop, they never get to kill it.
"""

import json
import logging
import os
import subprocess
from pathlib import Path

from .outputs import fit
from .shell import run_shell

log = logging.getLogger(__name__)

HOOKS_FILE = Path.home() / ".minicoder" / "hooks.json"
TIMEOUT = 10  # seconds, unless the hook has its own; a hung hook must not hang the agent
MOST = 6_000  # characters of what a post hook says


class Hooks:
    """Pre/post shell commands matched against tool names."""

    def __init__(self, pre: list[dict], post: list[dict]):
        self.pre = pre
        self.post = post

    def __bool__(self):
        return bool(self.pre or self.post)

    def run_pre(self, tool_name: str, tool_input: dict) -> str | None:
        """Fire matching PreToolUse hooks. A string return blocks the call and
        is what the model gets as the tool result; None means carry on."""
        payload = {"tool_name": tool_name, "tool_input": tool_input}
        for hook in self.pre:
            out = _fire(hook, payload)
            if out is not None and out.returncode == 2:
                reason = out.stderr.strip() or "no reason given"
                return "Blocked by hook: " + reason
        return None

    def run_post(self, tool_name: str, tool_input: dict, result: str) -> str:
        """Fire matching PostToolUse hooks. The call is done, so they can not block it: what
        they have to say about it is returned, for the model. Mostly nothing."""
        payload = {"tool_name": tool_name, "tool_input": tool_input, "tool_response": result}
        said = [out.stderr.strip() for hook in self.post if (out := _fire(hook, payload)) is not None and out.returncode == 2]
        return fit("\n".join(filter(None, said)), MOST)


def load_hooks(path: Path = HOOKS_FILE) -> Hooks:
    """Read hooks.json. A missing file means no hooks; a broken one gets one
    clear warning and is otherwise ignored."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return Hooks([], [])
    except (json.JSONDecodeError, OSError) as e:
        log.warning("ignoring %s: %s", path, e)
        return Hooks([], [])
    pre = [h for h in data.get("PreToolUse", []) if h.get("command")]
    post = [h for h in data.get("PostToolUse", []) if h.get("command")]
    return Hooks(pre, post)


def _fire(hook: dict, payload: dict):
    """Run one hook if its matcher applies (tool names or "*"), payload
    as JSON on stdin. None means it didn't match or failed and was skipped."""
    matcher = hook.get("matcher", "")
    if matcher not in ("", "*") and payload["tool_name"] not in matcher.split("|"):
        return None
    file = payload["tool_input"].get("file_path")
    env = {**os.environ, "MINICODER_FILE": os.path.abspath(os.path.expanduser(file)) if isinstance(file, str) else ""}
    try:
        proc = run_shell(
            hook["command"], check=False, input=json.dumps(payload),
            capture_output=True, text=True, encoding="utf-8", errors="replace", env=env,
            timeout=hook.get("timeout", TIMEOUT),
        )
    except (subprocess.TimeoutExpired, OSError) as e:
        log.warning("hook skipped (%s): %s", e.__class__.__name__, hook["command"])
        return None
    if proc.returncode not in (0, 2):
        log.warning("hook exited %d, skipped: %s", proc.returncode, hook["command"])
        return None
    return proc
