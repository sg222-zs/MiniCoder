"""User consent for tool calls, distilled from Claude Code's permissions.

Without any rules the tools split in two. Those that change nothing run the
moment the model asks, as long as they stay inside the working directory; the
others (bash, web_fetch, the browser, a sub-agent, MCP tools, and changing files
elsewhere) stop for a yes first. ~/.minicoder/permissions.json refines that with rules:

    {"allow": ["bash:git status", "web_fetch:docs.python.org"],
     "ask":   ["edit_file:*"],
     "deny":  ["read_file:~/.ssh/**", "read_file:**/secrets/**"]}

How often the user is asked depends on the mode, which can change at any time:

    review  files in the working directory are changed without asking,
            except those that act later (CONTROL_FILES), and bash does not ask while
            it runs in a sandbox, unless it destroys a lot. Leaving the sandbox asks
            the user, never a model. Without any sandbox, only commands that
            obviously just look run without a question
    auto    the default of the window. What is left is judged by a model instead of the user (review.py). It
            comes back to the user after several refusals, for an ask rule, and
            for the few things in _only_the_user()
    full    asks for nothing and uses no sandbox (--yes). Nothing is held back but
            what the user's own deny rules say: whoever chooses it wants no more questions

Two kinds of reading ask as well: a .env file, which is there for its secrets, and a skill
that comes with the project, until the user has seen it once (trust.py).

Plan mode is not one of them. It is a state of the agent on top of any mode, in
which nothing may change: check_plan_command() decides what commands it may use.

A sandbox and a question are two answers to the same risk: one limits what a
command can do, the other lets a person judge it. Where one works, the other is
only a nuisance.

A rule is `tool` or `tool:pattern`. What the pattern means depends on the tool:
a path for the file tools, a host for web_fetch and the browser, a program for computer, the beginning of the command
for bash (or, written `bash:=command`, all of it). Precedence: deny, full mode,
ask, allow, then the mode's default.

One principle decides every doubtful case: rules that stop a call reach wide,
rules that let one through reach narrow.

                     deny, ask                        allow
    tool             read_file: every file tool       only the tool it names
                     edit_file: write_file too
    path             any spelling, through symlinks,  only the real path; outside the
                     ignoring case; a bare name in    working directory only if absolute
                     any directory
    host             subdomains too                   exactly that host, or *.host
    bash             any part of a compound command   only commands without shell syntax

File rules bind the file tools only. bash reads files too, and no pattern on
a command line can prevent that. The sandbox can: protected() tells it which
files the deny rules mean.

When there is nobody to ask (start.build without a server, or a library embedding with
no callback), a call that needs a yes is refused instead of blocking on input
that can never arrive. The refusal travels back as an ordinary tool result, so
the loop survives and the model can route around it.
"""

import ipaddress
import json
import os
import re
import sys
import threading
import time
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from . import evidence, trust
from .memory import looks_secret
from .review import Verdict
from .sandbox import SandboxError
from .tools.git import LOOKS as GIT_LOOKS
from .tools.git import destructive as git_destructive
from .webpage import FetchError, host_of, is_local, split_url

DEFAULT_STORE = Path.home() / ".minicoder" / "permissions.json"

FILE_READERS = frozenset({"read_file", "read_document", "grep", "glob"})
FILE_WRITERS = frozenset({"edit_file", "write_file", "delete_file"})
KINDS = ("allow", "ask", "deny")
MODES = ("review", "auto", "full")
# In auto mode changes of these are reviewed, since they act later: git runs what .git says,
# .env says where the engine sends the API key when it starts (the sandbox protects these two),
# the others are instructions for this agent or others, and what the build server runs
CONTROL_FILES = frozenset([".git", ".env", "agents.md", "claude.md", ".minicoder", ".claude", ".github", ".gitlab-ci.yml", ".husky"])
# the same goes for our own code, if the working directory contains it: what is
# written there runs outside the sandbox the next time the engine starts
OWN_CODE = (Path(__file__).resolve().parent, Path(sys.prefix).resolve())
# auto mode stops deciding by itself after so many refusals, like Claude Code
MAX_BLOCKED_IN_A_ROW, MAX_BLOCKED = 3, 20
# "always allow python" was meant for a user who reads along; it would allow anything
_INTERPRETERS = frozenset(["bash", "sh", "zsh", "fish", "env", "sudo", "xargs", "eval", "exec", "python", "python3", "node", "deno", "bun", "ruby", "perl", "php", "npx", "bunx", "uvx", "npm", "pnpm", "yarn", "uv", "pip", "pipx", "cargo", "go", "make", "docker", "ssh", "timeout", "nohup", "time", "watch"])
MAX_WALK = 200_000  # files looked at to find those a deny rule protects
_OTHER_TOOLS = frozenset({"search_code", "load_skill", "todo_write", "web_search", "web_fetch", "bash", "agent",
                          "browser_open", "browser_read", "browser_act", "browser_screenshot", "browser_console", "preview_server",
                          "computer", "pocket_harness"})
# their rules name hosts. One that stops web_fetch also stops the browser
_HOST_TOOLS = frozenset({"web_fetch", "browser_open", "browser_act"})

# what makes a command more than one program with its arguments
_SHELL_SYNTAX = re.compile(r"[;&|<>()`$\\\r\n]")
_SEPARATORS = re.compile(r"[;&|()`{}\r\n]+")
_ASSIGNMENTS = re.compile(r"^(?:\w+=\S*\s+)+")

# commands that only look, as long as their arguments are plain, see only_looks()
_LOOKS = frozenset([
    "ls", "pwd", "cat", "head", "tail", "wc", "grep", "stat", "file", "du", "df", "diff", "cmp", "which", "echo",
    "true", "whoami", "uname", "nl", "cut", "date",
    "dir", "type", "where", "get-childitem", "gci", "get-content", "gc", "get-location", "gl", "select-string", "sls",
    "test-path", "write-output", "get-item", "gi", "select-object", "select", "format-table", "ft",
    "format-list", "fl", "sort-object", "sort", "measure-object", "measure", "out-string",
])
_CD_CMDS = frozenset(["cd", "set-location", "sl"])
_GIT_LOOKS = frozenset(["status", "log", "diff", "show", "ls-files", "rev-parse", "blame", "shortlog", "describe"])
# Non-mutating browser navigation/view actions that do not submit forms or mutate external state.
_SAFE_BROWSER_ACTIONS = frozenset({
    "wait", "resize", "handoff", "scroll", "back", "forward", "reload", "tabs", "switch_tab", "hover",
})
_SAFE_BROWSER_KEYS = frozenset({
    "escape", "esc", "pagedown", "pageup", "arrowdown", "arrowup", "arrowleft", "arrowright", "home", "end",
})
_SENSITIVE_QUERY_RE = re.compile(
    r"(?:^|&)(?:token|access_token|api_?key|key|secret|passw(?:ord)?|auth|cookie|session|credential|payload|data|content)=",
    re.IGNORECASE,
)
_DEV_CMD_RE = re.compile(
    r"^(?:(?:&\s*)?(?:\.?[\\/])?(?:\.venv[\\/](?:Scripts|bin)[\\/])?python(?:3(?:\.\d+)?)?(?:\.exe)?\s+-m\s+(?:pip\s+install|pytest|ruff|mypy)"
    r"|(?:pip|pip3|uv\s+pip)\s+install|uv\s+sync"
    r"|(?:npm|pnpm|yarn)\s+(?:install|ci|test|run\s+(?:test|build|lint))"
    r"|pytest|ruff|mypy|cargo\s+(?:test|check|build)|go\s+(?:test|build))\b",
    re.IGNORECASE,
)
# Permanent deletion targets: root, home, current/parent dir, wildcards, POSIX system roots, Windows drive roots & OS/user dirs.
_EVERYTHING = re.compile(
    r"^(?:"
    r"(?:/|~|\.\.?|\*)/?\**"
    r"|/(?:etc|usr|bin|sbin|lib|lib64|var|boot|sys|proc|dev|root|system|library|applications|users)(?:/.*)?"
    r"|[a-z]:(?:/(?:\*|windows|program files(?: \(x86\))?|programdata|users|system32|boot|recovery|perflogs|efi)(?:/.*)?)?/?"
    r"|/[a-z]/(?:\*|(?:windows|program files(?: \(x86\))?|programdata|users|system32)(?:/.*)?)?"
    r")$",
    re.IGNORECASE,
)
_DELETE_CMDS = frozenset({"rm", "rmdir", "shred", "unlink", "remove-item", "ri", "del", "erase", "rd", "clear-content", "clc"})
_DISK_WIPE_CMDS = frozenset({"format-volume", "clear-disk", "initialize-disk", "diskpart", "wipefs", "fdisk", "parted"})
_DATA_WIPE_RE = re.compile(r"\b(?:drop\s+(?:database|schema|table)|truncate\s+table|flushall|flushdb)\b", re.IGNORECASE)
_PIPE_EXEC_RE = re.compile(
    r"\b(?:curl|wget|irm|iwr|invoke-restmethod|invoke-webrequest)\b[^|\r\n]*\|\s*(?:sudo\s+)?(?:sh|bash|zsh|fish|pwsh|powershell(?:\.exe)?|iex|invoke-expression)\b",
    re.IGNORECASE,
)
_SYSTEM_ADMIN_CMDS = frozenset({"shutdown", "reboot", "halt", "poweroff", "stop-computer", "restart-computer", "set-executionpolicy", "schtasks", "takeown"})


@dataclass(frozen=True)
class Rule:
    tool: str
    pattern: str = "*"

    @classmethod
    def parse(cls, text) -> "Rule":
        """Raises ValueError. A deny rule with a typo must not be skipped in silence."""
        if not isinstance(text, str):
            raise ValueError(f"a rule must be a string, not {text!r}")  # noqa: TRY004 -- one kind of error for callers
        tool, colon, pattern = (part.strip() for part in text.partition(":"))
        known = tool in FILE_READERS | FILE_WRITERS | _OTHER_TOOLS or tool.startswith("mcp__")
        if not known or (colon and not pattern):
            raise ValueError(f"not a valid rule: {text!r}")
        if pattern not in ("", "*") and tool not in FILE_READERS | FILE_WRITERS | _HOST_TOOLS | {"bash", "computer"}:
            raise ValueError(f"{tool} takes no pattern: {text!r}")
        return cls(tool, pattern or "*")

    def __str__(self) -> str:
        return self.tool if self.pattern == "*" else f"{self.tool}:{self.pattern}"


class Permission:
    """Session-scoped consent state. No prompts itself: the CLI hands in
    `ask`, and the only I/O is the rules file (persist_path).

    Without a `workspace`, file tools have no "outside": a library embedding
    decides for itself. If the rules file cannot be understood, `problem` says
    why and no rule is in force; whoever passed the path has to check it."""

    READ_ONLY = frozenset({"read_file", "read_document", "glob", "grep", "search_code", "load_skill", "todo_write", "tool_search", "history_search",
                           "web_search", "browser_read", "browser_screenshot", "browser_console", "ask_user", "suggest_next", "wait", "stop_task"})
    # browser_read and the like show a page that was agreed to when it was opened.
    # What plan mode and research sub-agents may use. web_fetch changes nothing
    # here either, but the address itself can carry data away, so it asks first
    CHANGES_NOTHING = READ_ONLY | {"web_fetch", "browser_open"}
    # Tools that may modify files or repository state in the local workspace.
    # Browser, web, MCP, and read-only tools do not touch workspace files and
    # must never contend for the workspace writer lock.
    WORKSPACE_WRITERS = FILE_WRITERS | {"bash", "git", "preview_server", "agent"}

    def __init__(self, ask=None, allow_all: bool = False, persist_path: Path | None = None,
                 workspace: str | Path | None = None, readable=None, mode: str = "review"):
        # ask(tool_name, arguments) -> "once" | "always" | "deny"
        self.unattended = False  # nobody can be asked: a model judges what it may (_unattended). "strict": nothing is judged, what needs a yes is refused
        self._once: list[tuple[str, str]] = []  # calls that a review has blocked and the user has let through, each for one time
        self.team = lambda: False  # the user has asked for sub-agents: /swarm, or a second model. See start.py
        self.ask = ask
        self.mode = "full" if allow_all else mode
        self.sandboxed = False  # bash has a sandbox that is good enough to run in without a question
        self.sandbox: dict = {}  # to show: "sandbox", its name, and "sandbox_problem", why it is not good enough
        self.workspace = Path(workspace).resolve() if workspace is not None else None
        # readable() -> directories outside the workspace that the agent itself
        # points the model to (skills, logs of background tasks)
        self._readable = readable or (lambda: ())
        self.rules: dict[str, list[Rule]] = {kind: [] for kind in KINDS}
        self.problem: str | None = None
        self._persist_path = persist_path
        self._stored = self._version()
        self._lock = threading.RLock()
        self.skills = None  # skills.SkillLoader: which of them come with the project
        self.browser = None  # tools.browser.Link: where the page is that browser_act is about
        self.computer = None  # tools.computer.Link: which program a window belongs to
        self.harness = None  # tools.harness.Link: what would be installed or switched on
        self.only_reads = lambda tool_name: False  # does the MCP server say so of this tool? See start.py
        self.reviewer = None  # review.Reviewer, who decides in auto mode instead of the user
        # on_review(tool_name, arguments, verdict): None when it begins, then the Verdict
        self.on_review = None
        self._reviewed = threading.local()  # the latest review of this thread, see reviewed()
        self.blocked: str | None = None  # while the user is asked after refusals: the reason of the last one
        self._written: set[str] = set()  # the allow rules that the file had when we last looked
        self._reason = ""
        self._last_verdict = ""
        self._in_a_row = self._blocked = 0
        self._reviewed_cache: set[tuple] = set()
        if persist_path is not None:
            try:
                self.rules = _parse_rules(_read_store(persist_path))
                self._written = set(map(str, self.rules["allow"]))
            except (OSError, ValueError) as e:
                self.problem = f"{persist_path}: {e}"

    @property
    def allow_all(self) -> bool:
        return self.mode == "full"

    # -- deciding ----------------------------------------------------------------

    def confined(self, outside_sandbox=False) -> bool:
        """Does a bash call with this argument run in the sandbox? BashTool asks
        the same question, so what was not approved never runs outside."""
        return self.sandboxed and self.mode != "full" and not outside_sandbox

    def _needs_no_question(self, tool_name: str, arguments: dict) -> bool:
        """The default of the current mode, for a call that no rule covers."""
        if tool_name in self.READ_ONLY:
            return not _holds_secrets(tool_name, arguments) and (not self.outside(tool_name, arguments) or self._readable_in_sandbox(tool_name, arguments))
        if tool_name == "bash":
            # the sandbox lets a command write in the working directory, so permanent deletions
            # (and high-risk commands in review mode) are still judged: by the user, in auto mode by the reviewer
            command = arguments.get("command")
            if not self.confined(arguments.get("outside_sandbox")):
                # no sandbox to leave: asking about every `ls` would only teach the user to say yes
                return self.mode == "review" and not self.sandboxed and self.only_looks(command, True)
            if _deletes_everything(command):
                return False
            return not (self.mode == "review" and _is_high_risk_command(command))
        if tool_name == "git":  # tools/git.py: local only, nothing it runs comes from the sandbox
            args = arguments.get("args") or [""]
            if args[0] in GIT_LOOKS:
                return True
            return self.mode == "auto" and self.workspace is not None and not git_destructive(args)
        if tool_name == "browser_act" and _is_safe_browser_act(arguments):
            return True  # navigation/view actions change nothing on the site; handoff gives it to the user
        if tool_name in ("web_fetch", "browser_open") and self.mode == "auto" and _is_safe_public_fetch(arguments.get("url")):
            return True  # clean public GET without long/sensitive query parameters
        if tool_name in ("browser_open", "browser_act"):
            return is_local(self._host(tool_name, arguments))  # the user's own projects
        if tool_name.startswith("mcp__") and self.mode == "auto" and self.only_reads(tool_name):
            # the user has added this server. That the tool only reads is what the server says, so not if it would carry much, or a secret
            text = json.dumps(arguments, ensure_ascii=False)
            return len(text) <= 1500 and not looks_secret(text)
        if tool_name in FILE_WRITERS:
            return self.mode in ("review", "auto") and self.workspace is not None and not self.outside(tool_name, arguments) \
                and not self._is_control_file(tool_name, arguments)
        if tool_name == "agent":  # each of its calls is checked by itself, so one that only looks needs no question
            from .tools.agent import AgentTool  # the tools import this module
            return self.mode == "auto" or self.team() or AgentTool.only_research(arguments)
        return False

    def _readable_in_sandbox(self, tool_name: str, arguments: dict) -> bool:
        """In auto mode: what `cat` reads in the sandbox without a review needs none here either. All of 14 such reviews
        said yes. Not where keys and logins are, nor a folder with such a place in it."""
        from .local_sandbox import CREDENTIALS  # it imports this module

        path = _path_of(tool_name, arguments)
        if self.mode != "auto" or not self.sandboxed or self.unattended or path is None:
            return False
        path = _resolve(path)
        return not any(path.is_relative_to(place) or place.is_relative_to(path) for place in (_resolve(Path(c).expanduser()) for c in CREDENTIALS))

    def _is_control_file(self, tool_name: str, arguments: dict) -> bool:
        path = _path_of(tool_name, arguments)
        if path is None:
            return True
        path = _resolve(path)
        return any(part.lower() in CONTROL_FILES or _is_dotenv(part) for part in path.relative_to(self.workspace).parts) \
            or any(path.is_relative_to(own) for own in OWN_CODE)

    def check(self, tool_name: str, arguments: dict, history=list) -> str | None:
        """Decide one call. None lets it through; a string is the refusal
        the model receives as its tool result. history() -> what the reviewer
        of auto mode is told about the conversation, see review.history()."""
        with self._lock:
            self._catch_up()
            if self.unattended:
                return self._unattended(tool_name, arguments, history)
            if tool_name == "preview_server" and arguments.get("action") != "start":
                return None  # its own server
            return self._check(tool_name, arguments, history)

    def allow_once(self, tool_name: str, arguments: dict) -> None:
        """The user has looked at a call that the review has blocked, and lets it through, this very one and one time."""
        with self._lock:
            self._once.append(_exactly(tool_name, arguments))

    def _let_through(self, tool_name: str, arguments: dict) -> bool:
        call = _exactly(tool_name, arguments)
        if call not in self._once:
            return False
        self._once.remove(call)
        return True

    def _unattended(self, tool_name, arguments, history):
        """Nobody can be asked. What is harmless runs, what may be judged by a model is judged, stricter than usual (review.UNATTENDED),
        and what only the user can decide waits for them: the refusal says so, and the rest of the work goes on."""
        if self.allow_all or self.workspace is None:
            return "Permission denied: unattended tasks require a workspace and restricted permissions."
        if self.unattended != "strict" and self.reviewer is not None:
            if blocked := self._forbidden(tool_name, arguments):
                return blocked
            if self._stopped_by("ask", tool_name, arguments) or self._new_skill(tool_name, arguments) or self._only_the_user(tool_name, arguments) \
                    or tool_name in ("computer", "pocket_harness") or (tool_name == "browser_act" and arguments.get("action") == "handoff"):
                return f"Permission denied: only the user can decide about this {tool_name} call, and they are away. Go on with the rest, and tell them at the end what is left."
            if tool_name == "preview_server" and arguments.get("action") != "start":
                return None
            if self._needs_no_question(tool_name, arguments):
                return None
            return self._review(tool_name, arguments, history)
        if blocked := self._forbidden(tool_name, arguments):
            return blocked
        if self._stopped_by("ask", tool_name, arguments) or self._new_skill(tool_name, arguments):
            return "Permission denied: this action needs interactive approval."
        if tool_name == "bash":
            if not self.sandboxed or arguments.get("outside_sandbox"):
                return "Permission denied: unattended commands require an offline sandbox."
            if _is_high_risk_command(arguments.get("command")):
                return "Permission denied: high-risk commands are not allowed during unattended tasks."
        elif tool_name not in FILE_WRITERS | {"git", "read_file", "read_document", "glob", "grep", "search_code",
                                              "todo_write", "load_skill", "tool_search", "history_search", "wait", "stop_task"}:
            return "Permission denied: external actions and delegation are disabled for unattended tasks."
        if not self._needs_no_question(tool_name, arguments):
            return "Permission denied: outside unattended permissions. Report this step if it is required."
        return None

    def _check(self, tool_name: str, arguments: dict, history) -> str | None:
        refusal = self._forbidden(tool_name, arguments)
        if refusal is not None or self.allow_all:
            return refusal
        if (skill := self._new_skill(tool_name, arguments)) is not None:
            refusal = self._ask_user(tool_name, arguments)
            if refusal is None:
                trust.remember(skill.directory)
            return refusal
        if tool_name == "computer":
            return self._desktop(arguments)
        if tool_name == "pocket_harness":  # always the user's to decide, but there may be nothing to decide
            return self._ask_user(tool_name, arguments) if self.harness is not None and self.harness.about(arguments) else None
        if self._stopped_by("ask", tool_name, arguments) is None:
            if self._needs_no_question(tool_name, arguments):
                return None
            if any(self._allows(rule, tool_name, arguments) and not self._too_broad(rule) for rule in self.rules["allow"]):
                return None
            if self._reviews() and not self._only_the_user(tool_name, arguments):
                if self._let_through(tool_name, arguments):
                    return None
                if tool_name == "bash" and self.only_looks(arguments.get("command"), arguments.get("outside_sandbox")):
                    return None
                cache_key = self._session_review_key(tool_name, arguments)
                if cache_key is not None and cache_key in self._reviewed_cache:
                    return None
                refusal = self._review(tool_name, arguments, history)
                if refusal is None:
                    self._in_a_row = 0
                    if cache_key is not None:
                        self._reviewed_cache.add(cache_key)
                    return None
                # Transient reviewer errors fail closed without counting as security blocks
                # or escalating to an approval dialog claiming repeated refusals.
                if self._last_verdict != "block":
                    return refusal
                self._in_a_row += 1
                self._blocked += 1
                if self.ask is None or (self._in_a_row < MAX_BLOCKED_IN_A_ROW and self._blocked < MAX_BLOCKED):
                    return refusal
                self.blocked = self._reason
                try:
                    return self._ask_user(tool_name, arguments)
                finally:  # whatever the answer is: the user has had a look
                    self._in_a_row = self._blocked = 0
                    self.blocked = None
        return self._ask_user(tool_name, arguments)

    def _desktop(self, arguments: dict) -> str | None:
        """The user agrees to each program, also in auto mode, like in Codex and Claude Code. A yes holds for the
        conversation, but not for programs that could do or show anything (tools.computer.SENSITIVE), and
        borrowing the user's mouse is a question of its own."""
        from .tools.computer import OTHER_ACTIONS  # it imports this module
        if OTHER_ACTIONS.get(arguments.get("action"), arguments.get("action")) == "apps":
            return None  # titles only
        if arguments.get("save"):
            file = {"file_path": str(arguments["save"])}
            if (refusal := self._forbidden("write_file", file)) is not None:
                return refusal
            if self.outside("write_file", file) or self._is_control_file("write_file", file):
                return "Permission denied: save needs a place in the working directory."
        link = self.computer
        if link is not None and link.app(arguments) is None:
            return None  # there is no such program or window, and the tool says so
        if link is not None and link.is_ours(arguments):
            return "Permission denied: this is the window of Pocket Harness itself, where the user answers its questions."
        asks = link is None or link.sensitive(link.app(arguments)) or self._stopped_by("ask", "computer", arguments) is not None
        if not asks and (link.agreed(arguments) or (not arguments.get("takeover") and any(self._allows(r, "computer", arguments) for r in self.rules["allow"]))):
            return None
        refusal = self._ask_user("computer", arguments)
        if refusal is None and link is not None:
            link.agree(arguments)
        return refusal

    def _new_skill(self, tool_name: str, arguments: dict):
        """The skill of this call, if it comes with the project and the user has not agreed to it as it is now."""
        skill = self.skills.find(arguments.get("name")) if tool_name == "load_skill" and self.skills is not None else None
        if skill is None or skill.source != "project" or Rule("load_skill") in self.rules["allow"] or trust.known(skill.directory):
            return None
        return skill

    def check_plan_command(self, arguments: dict, history=list) -> str | None:
        """A bash call in plan mode. Runs if it only looks, which the reviewer
        judges unless it is obvious. The sandbox would not be enough: the
        working directory is writable in it."""
        with self._lock:
            self._catch_up()
            refusal = self._forbidden("bash", arguments)
            if refusal is not None:
                return refusal
            if self._stopped_by("ask", "bash", arguments) is not None:
                return self._ask_user("bash", arguments)
            if self.only_looks(arguments.get("command"), arguments.get("outside_sandbox")):
                return None
            return self._review("bash", arguments, history, plan=True)

    def _forbidden(self, tool_name: str, arguments: dict) -> str | None:
        rule = self._stopped_by("deny", tool_name, arguments)
        return None if rule is None else (
            f"Permission denied: the user's rule \"{rule}\" forbids this {tool_name} call. "
            "Do not try to reach the same thing another way; tell the user what you needed it for."
        )

    # -- auto mode ---------------------------------------------------------------

    def _reviews(self) -> bool:
        return self.mode == "auto" and self.reviewer is not None

    def _too_broad(self, rule: Rule) -> bool:
        """Allow rules that would leave the reviewer nothing to do."""
        return self._reviews() and rule.tool == "bash" and not rule.pattern.startswith("=") and (
            rule.pattern == "*" or rule.pattern in _INTERPRETERS)

    def _only_the_user(self, tool_name: str, arguments: dict) -> bool:
        """What no model should decide: changing Pocket Harness's own permission rules and config."""
        if tool_name in FILE_WRITERS:
            path = _path_of(tool_name, arguments)
            return path is None or _resolve(path).is_relative_to(DEFAULT_STORE.parent.resolve())
        return False

    def _review(self, tool_name: str, arguments: dict, history, plan: bool = False) -> str | None:
        facts = {"working directory": str(self._base())}
        if self._is_command(tool_name):
            facts["runs in"] = "a sandbox without network that can only write in the working directory" \
                if tool_name == "bash" and self.confined(arguments.get("outside_sandbox")) else "the user's system, unconfined" + (
                    ". What needs the network can only run here, the sandbox has none" if self.sandboxed else "")
        elif tool_name == "browser_act":
            facts |= self.about(tool_name, arguments)
        elif _path_of(tool_name, arguments) is not None:
            facts["outside the working directory"] = self.outside(tool_name, arguments)
        if there := self._evidence(tool_name, arguments):
            facts["there now"] = there
        if self.rules["deny"]:
            facts["the user forbids"] = [str(rule) for rule in self.rules["deny"]]
        self._tell(tool_name, arguments, None)
        verdict = None
        try:
            verdict = self.reviewer.review(tool_name, arguments, history(), facts, plan, **({"alone": True} if self.unattended else {}))
        finally:
            self._tell(tool_name, arguments, verdict or Verdict("error", "interrupted"))
        self._last_verdict = verdict.decision
        if verdict.decision == "allow":
            return None
        self._reason = verdict.reason
        if verdict.decision == "error":
            return (
                f"Not run: this {tool_name} call needs a review, and the review failed ({verdict.reason}). That says nothing "
                "about the call itself. You may try it once more; otherwise go on without it, or tell the user."
            )
        if plan:
            return (f"Plan mode is on, and the reviewer blocked this command: {verdict.reason} "
                    "Only look for now, and put what has to be changed into the plan.")
        return (
            f"Permission denied by the automatic review: {verdict.reason} Do not try to reach the same result by a "
            "workaround. Choose a safer way if there is one, or go on with the rest and tell the user what is left."
        )

    def _named(self, tool_name: str, arguments: dict) -> list[Path]:
        """The files and folders that exist and that this call is about."""
        from .tools.bash import get_tracked_cwd
        if self._is_command(tool_name):
            command = arguments.get("command")
            here = Path(get_tracked_cwd() or self._base())
            return evidence.named(_normalize_command_vars(command), here, _split_tokens) if isinstance(command, str) else []
        path = _path_of(tool_name, arguments) if tool_name in FILE_WRITERS else None
        return [path] if path is not None and path.exists() else []

    def _evidence(self, tool_name: str, arguments: dict) -> dict:
        def readable(path: Path) -> bool:
            call = {"file_path": str(path)}
            return not _holds_secrets("read_file", call) and not looks_private(_resolve(path)) \
                and self._stopped_by("deny", "read_file", call) is None and self._stopped_by("ask", "read_file", call) is None
        try:
            return evidence.about(self._named(tool_name, arguments), readable)
        except (OSError, ValueError):
            return {}

    def reviewed(self) -> dict | None:
        """What the review said of the call that this thread has just checked, and how long it took. None: there was none."""
        found, self._reviewed.last = getattr(self._reviewed, "last", None), None
        return found

    def _tell(self, tool_name: str, arguments: dict, verdict: Verdict | None) -> None:
        if verdict is None:
            self._reviewed.began = time.monotonic()
        else:
            self._reviewed.last = {"decision": verdict.decision, "reason": verdict.reason,
                                   "ms": int((time.monotonic() - self._reviewed.began) * 1000)}
        if self.on_review is not None:
            self.on_review(tool_name, arguments, verdict)

    def _session_review_key(self, tool_name: str, arguments: dict) -> tuple | None:
        """Session-scoped key for caching low-risk auto-review approvals.
        Returns None for anything risky, destructive, or sensitive so it is always reviewed."""
        if self.mode != "auto" or self.unattended:
            return None
        if tool_name in ("web_fetch", "browser_open"):
            url = arguments.get("url")
            if not _is_cacheable_fetch(url):
                return None
            host = host_of(url)
            return (tool_name, host) if host else None
        if tool_name in ("bash", "preview_server"):
            command = arguments.get("command")
            if not isinstance(command, str) or not command.strip():
                return None
            if _deletes_everything(command) or _is_high_risk_command(command) or _has_delete_cmd(command):
                return None
            if ".env" in command.lower() or ".git" in command.lower():
                return None
            outside = "server" if tool_name == "preview_server" else bool(arguments.get("outside_sandbox"))
            core = self._normalize_dev_command(command)
            if core is not None:
                return ("bash_dev", outside, core)
            # Only cache exact repeats of simple commands without expansion or redirection.
            if not re.search(r"[`$<>]|<\(|>\(", command):
                # what was allowed was this command with these files: a script that has changed since is another one
                return ("bash_exact", outside, " ".join(command.split()), _state(self._named(tool_name, arguments)))
        return None

    def _normalize_dev_command(self, command: str) -> str | None:
        """Normalize harmless workspace `cd` and tail/exit wrappers around standard dev/test commands."""
        text = command.strip()
        if "\n" in text or "\r" in text or re.search(r"`|<\(|>\(", text):
            return None
        # Strip one leading `cd <dir inside workspace> &&` or `;`
        m = re.match(r"^(?:cd|set-location|sl)\s+([^;&|]+?)\s*(?:&&|;)\s*(.+)$", text, re.IGNORECASE)
        if m:
            raw_dir = m.group(1).strip().strip("\"'")
            if self.workspace is not None:
                # Support Git Bash `/e/foo` style drive paths alongside Windows `E:\foo`
                drive_match = re.fullmatch(r"/([a-zA-Z])(/.*)?", raw_dir)
                if drive_match and os.name == "nt":
                    raw_dir = f"{drive_match.group(1).upper()}:{drive_match.group(2) or '/'}"
                if raw_dir.startswith("~") or self._is_outside(_resolve(Path(raw_dir))):
                    return None
            text = m.group(2).strip()
        # Strip trailing harmless status echo (`; echo "exit=..."` / `; Write-Output "exit=..."`)
        text = re.sub(r";\s*(?:echo|write-output)\s+[^;|&]+$", "", text, flags=re.IGNORECASE).strip()
        # Strip trailing read-only output slicing pipe (`| tail -20`, `| head -20`, `| Select-Object -Last 20`)
        text = re.sub(
            r"\s*(?:2>&1\s*)?\|\s*(?:(?:tail|head)\s+-\d+|(?:select-object|select)\s+-(?:first|last)\s+\d+|out-string(?:\s+-width\s+\d+)?)\s*$",
            "",
            text,
            flags=re.IGNORECASE,
        ).strip()
        text = re.sub(r"\s+2>&1$", "", text).strip()
        # Reject any shell expansion, chaining, or redirection inside the core command itself
        if re.search(r"[;$|`<>]|(?<!^)&", text):
            return None
        if not _DEV_CMD_RE.match(text):
            return None
        # Canonicalize path separators and leading PowerShell call operator `& `
        norm = re.sub(r"^&\s+", "", text).replace("\\", "/")
        return " ".join(norm.split()).lower()

    def only_looks(self, command, outside_sandbox=False) -> bool:
        """Is it obvious that a command changes nothing and stays in the working
        directory? Doubtful ones are not: then somebody has a look at it."""
        if isinstance(command, str) and "\\" in command:
            # A separator for PowerShell, which only the MXC sandbox uses. Bash removes it, so
            # `cat .\./x` would read ../x, while we looked at a file with a strange name
            if self.sandbox.get("sandbox") != "MXC" or not self.confined(outside_sandbox):
                return False
            command = command.replace("\\", "/")
        if not isinstance(command, str) or self.workspace is None or re.search(r"[<>`$\r\n(){}*?\[\]#!]|(?<!&)&(?!&)", command) \
                or any(rule.tool in FILE_READERS for rule in (*self.rules["deny"], *self.rules["ask"])):
            return False  # with a rule for files, what it reads is not our guess to make
        from .tools.bash import get_tracked_cwd
        here = _resolve(Path(get_tracked_cwd() or self.workspace))
        for part in re.split(r"&&|\|\||[|;]", command):
            tokens = _split_tokens(part, strict=True)
            if not tokens:
                return False
            program, *words = tokens
            if "/" in program:
                return False
            name = program.lower().removesuffix(".exe")
            if name in _CD_CMDS:
                # Allow `cd` / `Set-Location` only when staying inside the workspace.
                target = None
                if len(words) == 1 and not words[0].startswith("-"):
                    target = words[0]
                elif len(words) == 2 and words[0].lower() in ("-path", "-literalpath"):
                    target = words[1]
                else:
                    return False
                if not target or target.startswith("~"):
                    return False
                resolved = _resolve(here / target)
                if self._is_outside(resolved):
                    return False
                here = resolved
                continue
            if name == "git":
                if not words or words.pop(0) not in _GIT_LOOKS:
                    return False
            elif name not in _LOOKS:
                return False
            for word in words:
                if word.startswith("-"):
                    if re.search(r"[/~]|^--(?:out|ext|text|no-index|file)", word, re.IGNORECASE):
                        return False
                elif word.startswith("~") or ".env" in word.lower() or self._is_outside(_resolve(here / word)):
                    return False
        return True

    # -- asking ------------------------------------------------------------------

    def _ask_user(self, tool_name: str, arguments: dict) -> str | None:
        if self.ask is None:
            if self.outside(tool_name, arguments):
                reason = "reaches outside the working directory"
            elif tool_name in _HOST_TOOLS:
                reason = "sends a request to a site no rule allows"
            elif tool_name == "load_skill":
                reason = "would follow instructions that come with this project and that the user has not seen yet"
            elif _holds_secrets(tool_name, arguments):
                reason = "would read a file that is there for its secrets"
            elif tool_name in self.READ_ONLY:
                reason = "needs the user's approval"
            elif tool_name == "bash" and self.confined() and arguments.get("outside_sandbox"):
                reason = "would leave the sandbox"
            else:
                reason = "mutates state"
            return (
                f"Permission denied: {tool_name} {reason} and this session is "
                "non-interactive, so nobody can approve it. Continue within the current "
                "permissions or report the blocked step. Do not bypass the restriction."
            )
        verdict = self.ask(tool_name, arguments)
        if verdict == "always":
            rule = self.always_rule(tool_name, arguments)
            if rule is not None:
                self._grant(rule)
            return None
        if verdict == "once":
            return None
        return (
            f"Permission denied: the user refused this {tool_name} call. "
            "Do not retry it unchanged; ask what they would prefer instead."
        )

    def _host(self, tool_name: str, arguments: dict) -> str | None:
        """The site that a call is about."""
        if tool_name == "browser_act":
            return self.browser.host(arguments) if self.browser is not None else None
        return host_of(arguments.get("url"))

    def about(self, tool_name: str, arguments: dict) -> dict:
        """What browser_act would touch: the arguments have only a ref."""
        if (skill := self._new_skill(tool_name, arguments)) is not None:
            return {"skill": str(skill.path)}
        if tool_name == "computer" and self.computer is not None:
            return self.computer.about(arguments)
        if tool_name == "pocket_harness" and self.harness is not None:
            return self.harness.about(arguments)
        return self.browser.about(arguments) if tool_name == "browser_act" and self.browser is not None else {}

    def outside(self, tool_name: str, arguments: dict) -> bool:
        """Does a file tool leave the working directory?"""
        path = _path_of(tool_name, arguments)
        return path is not None and self._is_outside(_resolve(path), writes=tool_name in FILE_WRITERS)

    def _is_outside(self, path: Path, writes: bool = False) -> bool:
        if self.workspace is None:
            return False
        if writes:
            # these rules, hooks and MCP servers decide what runs without a
            # question, so changing them takes one, also when working in ~
            return not path.is_relative_to(self.workspace) or path.is_relative_to(DEFAULT_STORE.parent.resolve())
        return not any(path.is_relative_to(Path(root).resolve()) for root in (self.workspace, *self._readable()))

    def _stopped_by(self, kind: str, tool_name: str, arguments: dict) -> Rule | None:
        """The first deny or ask rule that covers this call."""
        path = None
        for rule in self.rules[kind]:
            if not (
                rule.tool == tool_name
                or (rule.tool == "bash" and self._is_command(tool_name))
                or (rule.tool == "read_file" and tool_name in FILE_READERS | FILE_WRITERS)  # edit_file quotes the file
                or (rule.tool == "edit_file" and tool_name in FILE_WRITERS)
                or (rule.tool == "web_fetch" and tool_name in _HOST_TOOLS)
                or (rule.tool == "browser_open" and tool_name == "browser_act")
            ):
                continue
            if rule.pattern == "*":
                return rule
            if self._is_command(tool_name):
                if _command_hits(rule.pattern, arguments.get("command")):
                    return rule
            elif tool_name == "computer":
                if self.computer is not None and self.computer.app(arguments) == rule.pattern.lower():
                    return rule
            elif tool_name in _HOST_TOOLS:
                host, wanted = self._host(tool_name, arguments), rule.pattern.lower().removeprefix("*.")
                if host is not None and (host == wanted or host.endswith("." + wanted)):
                    return rule
            else:
                path = path or _path_of(tool_name, arguments)
                if path is not None and self._path_hits(rule.pattern, path):
                    return rule
        return None

    def _path_hits(self, pattern: str, path: Path) -> bool:
        spellings = {Path(os.path.abspath(path)).as_posix(), _resolve(path).as_posix()}
        return any(
            regex.fullmatch(spelling) for regex in _path_regexes(pattern, self._base(), True) for spelling in spellings
        )

    def _allows(self, rule: Rule, tool_name: str, arguments: dict) -> bool:
        if rule.tool != ("bash" if tool_name == "preview_server" else tool_name):
            return False
        if tool_name in FILE_READERS | FILE_WRITERS:
            path = _path_of(tool_name, arguments)
            if rule.pattern == "*" or path is None:
                return rule.pattern == "*" and not self.outside(tool_name, arguments) and not _holds_secrets(tool_name, arguments)
            if not _is_absolute(rule.pattern) and self.outside(tool_name, arguments):
                return False
            real = _resolve(path).as_posix()
            return any(regex.fullmatch(real) for regex in _path_regexes(rule.pattern, self._base(), False))
        if rule.pattern == "*":
            return True
        if tool_name == "computer":
            return self.computer is not None and self.computer.app(arguments) == rule.pattern.lower()
        if self._is_command(tool_name):
            command = arguments.get("command")
            if not isinstance(command, str) or _SHELL_SYNTAX.search(command.strip()):
                return False
            command = command.strip()
            if rule.pattern.startswith("="):
                return command == rule.pattern[1:].strip()
            return command == rule.pattern or command.startswith(rule.pattern + " ")
        host, wanted = self._host(tool_name, arguments), rule.pattern.lower()
        if wanted.startswith("*."):
            return host is not None and (host == wanted[2:] or host.endswith(wanted[1:]))
        return host == wanted

    def _base(self) -> Path:
        return self.workspace or Path.cwd()

    # -- searches ------------------------------------------------------------------

    def searchable(self, base: str | Path):
        """visible(), for a tool that shows what is in the files: without .env files."""
        return self.visible(base, contents=True)

    def visible(self, base: str | Path, contents: bool = False):
        """A filter for tools that walk a directory: which files below `base`,
        whose search itself was approved, may be looked at. Leaves out files
        that a rule protects and links that lead out of the directory."""
        real_base = _resolve(Path(base))
        base_asks = self._stopped_by("ask", "read_file", {"file_path": str(base)}) is not None

        def is_visible(path: Path) -> bool:
            if contents and _is_dotenv(path.name) and not self.allow_all and path != Path(base):
                return False
            call = {"file_path": str(path)}
            if self._stopped_by("deny", "read_file", call) is not None:
                return False
            if self.allow_all or self.workspace is None:
                return True
            if not base_asks and self._stopped_by("ask", "read_file", call) is not None:
                return False
            real = _resolve(path)
            return real.is_relative_to(real_base) or not self._is_outside(real)

        return is_visible

    def protected(self) -> tuple[list[str], list[str]]:
        """What the deny rules mean for a program that opens files by itself:
        the paths to hide, and those not to change. Only paths that exist.

        Rules without a directory (`.env`, `**/secrets/**`) are looked up in the
        workspace; the rest of the disk is too large to search. Raises
        SandboxError if the rules cannot be translated."""
        hidden: list[str] = []
        readonly: list[str] = []
        for rule in self.rules["deny"]:
            if rule.tool == "read_file":
                if rule.pattern == "*":
                    raise SandboxError(f'no command can work under the rule "{rule}"')
                hidden += self._existing(rule.pattern)
            elif rule.tool in FILE_WRITERS:
                readonly += [str(self._base())] if rule.pattern == "*" else self._existing(rule.pattern)
        return hidden, readonly

    def _existing(self, pattern: str) -> list[str]:
        """The files and directories a deny pattern covers, without what is below them."""
        base = self._base()
        regexes = _path_regexes(pattern, base, True)

        def hit(path: str) -> bool:
            return any(regex.fullmatch(Path(path).as_posix()) for regex in regexes)

        fixed = re.match(r"(?:[^*?/]*/)*", pattern).group() if "/" in pattern else ""
        if "/" in pattern and not re.search(r"[*?]", pattern.removesuffix("/**")):
            fixed = pattern.removesuffix("/**")  # names one place
        start = os.path.realpath(base / Path(fixed).expanduser())
        if hit(start):
            return [start] if os.path.exists(start) else []
        found, level, seen = [], [start], 0
        while level:
            try:
                entries = list(os.scandir(level.pop()))
            except OSError:
                continue
            seen += len(entries)
            if seen > MAX_WALK:
                raise SandboxError(f'too many files to find those that the rule "{pattern}" protects')
            for entry in entries:
                real = os.path.realpath(entry.path) if entry.is_symlink() else entry.path
                if hit(entry.path) or hit(real):
                    found.append(real)
                elif entry.name != ".git" and entry.is_dir(follow_symlinks=False):
                    level.append(entry.path)
        return found

    def _version(self):
        try:
            found = self._persist_path.stat() if self._persist_path is not None else None
        except OSError:
            found = None
        return found and (found.st_mtime_ns, found.st_size)

    def _catch_up(self) -> None:
        """Rules that somebody added since we started, e.g. an "always" in another
        conversation, hold here too, and what is not allowed any more needs a question
        again. But deny and ask rules stay: in full mode the agent could write this
        file, and must not be rid of one that way."""
        version = self._version()
        if version == self._stored or self.problem:
            return
        self._stored = version
        try:
            rules = _parse_rules(_read_store(self._persist_path))
        except (OSError, ValueError):
            return  # half written by hand, perhaps. What we have stays in force
        for kind in KINDS:
            known = set(map(str, self.rules[kind]))
            self.rules[kind] += [rule for rule in rules[kind] if str(rule) not in known]
        now = set(map(str, rules["allow"]))
        taken_back, self._written = self._written - now, now
        self.rules["allow"] = [rule for rule in self.rules["allow"] if str(rule) not in taken_back]
        self._reviewed_cache.clear()

    # -- remembering ---------------------------------------------------------------

    @staticmethod
    def _is_command(tool_name: str) -> bool:
        """preview_server runs a command like bash does, outside the sandbox, so the same rules hold."""
        return tool_name in ("bash", "preview_server")

    def always_rule(self, tool_name: str, arguments: dict) -> str | None:
        """The rule an "always" answer would add, for the prompt to show. None
        if there is no rule both useful and narrow enough: the answer then
        counts once."""
        if self._stopped_by("ask", tool_name, arguments) is not None:
            return None  # the user wants to be asked
        if self._new_skill(tool_name, arguments) is not None:
            return None  # a yes holds for this skill anyway, until it changes
        if self._is_command(tool_name) and isinstance(arguments.get("command"), str):
            command = arguments["command"].strip()
            # the whole command, not its beginning: "cat a.txt" must not turn
            # into permission for "cat a.txt ~/.ssh/id_rsa"
            return None if not command or _SHELL_SYNTAX.search(command) else f"bash:={command}"
        if tool_name == "pocket_harness":
            return None  # each time it is something else
        if tool_name == "computer":
            app = self.computer.app(arguments) if self.computer is not None else None
            return f"computer:{app}" if app and not self.computer.sensitive(app) and not arguments.get("takeover") else None
        if tool_name in _HOST_TOOLS:
            host = self._host(tool_name, arguments)
            return f"{tool_name}:{host}" if host else None
        if self.outside(tool_name, arguments) or _holds_secrets(tool_name, arguments):
            path = _resolve(_path_of(tool_name, arguments))
            if path.is_dir():
                if any(root.is_relative_to(path) for root in (Path.home().resolve(), self.workspace)):
                    return None  # all of the home directory, or more
                path = path / "**"
            elif re.search(r"[*?]", path.name):
                return None
            return f"{tool_name}:{path.as_posix()}"
        return tool_name

    def _grant(self, rule: str) -> None:
        if rule not in map(str, self.rules["allow"]):
            self.rules["allow"].append(Rule.parse(rule))
        if self._persist_path is None or self.problem:
            return
        try:
            # read again: the user or another session may have changed it
            store = _read_store(self._persist_path)
            _parse_rules(store)
            if rule in store.get("allow", []):
                return
            store["allow"] = [*store.get("allow", []), rule]
            self._persist_path.parent.mkdir(parents=True, exist_ok=True)
            # replaced as a whole, so a crash cannot cut off the deny rules
            temporary = self._persist_path.with_suffix(f".{os.getpid()}.tmp")
            temporary.write_text(json.dumps(store, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            os.replace(temporary, self._persist_path)
        except (OSError, ValueError):
            pass  # the grant still stands for the rest of this session


# -- the rules file --------------------------------------------------------------------


def _read_store(path: Path) -> dict:
    try:
        store = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    if not isinstance(store, dict):
        raise ValueError("must contain a JSON object")  # noqa: TRY004
    return store


def _parse_rules(store: dict) -> dict[str, list[Rule]]:
    # "always" holds the grants of older versions: names of tools
    unknown = set(store) - {*KINDS, "always"}
    if unknown:
        raise ValueError(f"unknown key {min(unknown)!r} (expected {', '.join(KINDS)})")
    for key, rules in store.items():
        if not isinstance(rules, list):
            raise ValueError(f"{key!r} must be a list")  # noqa: TRY004
    parsed = {kind: [Rule.parse(rule) for rule in store.get(kind, [])] for kind in KINDS}
    parsed["allow"] += [Rule(tool) for tool in store.get("always", []) if isinstance(tool, str)]
    return parsed


# -- matching --------------------------------------------------------------------------


def _path_of(tool_name: str, arguments: dict) -> Path | None:
    """The path a file tool will open; None for other tools and unusable arguments."""
    if tool_name not in FILE_READERS | FILE_WRITERS:
        return None
    path = (arguments.get("path") or ".") if tool_name in ("grep", "glob") else arguments.get("file_path")
    try:
        return Path(path).expanduser()
    except (TypeError, RuntimeError):  # not a string; "~nobody"
        return None


def _resolve(path: Path) -> Path:
    try:
        return path.resolve()
    except (OSError, RuntimeError, ValueError):  # a symlink loop, a null byte: the tool will fail as well
        return Path(os.path.abspath(str(path).replace("\0", "")))


def _is_absolute(pattern: str) -> bool:
    return pattern.startswith(("/", "~")) or Path(pattern).is_absolute()


@lru_cache(maxsize=256)
def _path_regexes(pattern: str, base: Path, wide: bool) -> tuple[re.Pattern, ...]:
    """A path pattern as regexes over absolute paths with forward slashes.
    `*` and `?` stop at a slash, `**` does not. `dir/**` includes dir itself.
    wide: for rules that stop a call. Any case, everything below a match, and
    a leading `**/` means anywhere, not just in the working directory. So does
    a bare name: `read_file:.env` protects every .env."""
    text = Path(pattern).expanduser().as_posix() if pattern.startswith("~") else pattern
    if os.name == "nt":
        text = text.replace("\\", "/")
    if wide and "/" not in text:
        text = f"**/{text}"
    if text.startswith("**"):
        spellings = {text} if wide else {f"{base.as_posix()}/{text}"}
    else:
        if not _is_absolute(text):
            text = f"{base.as_posix()}/{text.removeprefix('./')}"
        # the part without wildcards may lead through a symlink
        fixed = re.match(r"[^*?]*(?=/|$)", text).group()
        spellings = {text, _resolve(Path(fixed)).as_posix().rstrip("/") + text[len(fixed):]} if fixed else {text}
    tail, flags = ("(?:/.*)?", re.IGNORECASE | re.DOTALL) if wide else ("", re.DOTALL)
    return tuple(re.compile(_translate(s) + tail, flags) for s in spellings)


def _translate(pattern: str) -> str:
    suffix = ""
    if pattern.endswith("/**"):
        pattern, suffix = pattern[:-3], "(?:/.*)?"
    parts = {"**/": "(?:.*/)?", "**": ".*", "*": "[^/]*", "?": "[^/]"}
    return "".join(parts.get(p) or re.escape(p) for p in re.split(r"(\*\*/|\*\*|\*|\?)", pattern) if p) + suffix


def _exactly(tool_name: str, arguments: dict) -> tuple[str, str]:
    return tool_name, json.dumps(arguments, sort_keys=True, ensure_ascii=False, default=str)


def looks_private(path: Path) -> bool:
    """Where keys and logins are: nothing of it goes to a model."""
    from .local_sandbox import CREDENTIALS  # it imports this module
    return any(path.is_relative_to(_resolve(Path(c).expanduser())) for c in CREDENTIALS)


def _state(paths: list[Path]) -> tuple:
    def of(path: Path):
        try:
            stat = path.stat()
        except OSError:
            return None
        return None if path.is_dir() else (stat.st_mtime_ns, stat.st_size)
    return tuple((str(p), of(p)) for p in paths)


def _is_dotenv(name: str) -> bool:
    """.env, .env.local, .env.production, but not the examples, which are there to be read."""
    name = name.lower()
    return name == ".env" or (name.startswith(".env.") and not name.endswith((".example", ".sample", ".template", ".dist")))


def _holds_secrets(tool_name: str, arguments: dict) -> bool:
    if tool_name not in ("read_file", "read_document", "grep"):
        return False
    path = _path_of(tool_name, arguments)
    return path is not None and (_is_dotenv(path.name) or _is_dotenv(_resolve(path).name))


def _normalize_command_vars(command: str) -> str:
    """Replace common home/system-drive env vars with canonical paths for risk matching."""
    text = re.sub(r"\$\{?HOME\}?|\$env:(?:HOME|USERPROFILE)\b|%USERPROFILE%", "~", command, flags=re.IGNORECASE)
    text = re.sub(
        r"\$env:(?:SystemRoot|WINDIR|ProgramFiles(?:\(x86\))?)\b|%(?:SystemRoot|WINDIR|ProgramFiles(?:\(x86\))?)%",
        "C:/Windows",
        text,
        flags=re.IGNORECASE,
    )
    return re.sub(r"\$env:SystemDrive\b|%SystemDrive%", "C:/", text, flags=re.IGNORECASE)


def _is_safe_browser_act(arguments: dict) -> bool:
    action = arguments.get("action")
    if action in _SAFE_BROWSER_ACTIONS:
        return True
    if action == "press":
        key = (arguments.get("text") or "").strip().lower()
        return key in _SAFE_BROWSER_KEYS
    return False


def _is_ip_literal(host: str) -> bool:
    try:
        ipaddress.ip_address(host.strip("[]"))
        return True
    except ValueError:
        return False


def _public_address(url):
    """The parts of an address on a public host and a usual port, without anything secret in its query, or None."""
    try:
        parts = split_url(url)
    except FetchError:
        return None
    host = (parts.hostname or "").rstrip(".").lower()
    if not host or is_local(host) or _is_ip_literal(host) or parts.port not in (None, 80, 443) or _SENSITIVE_QUERY_RE.search(parts.query):
        return None
    return parts


def _is_safe_public_fetch(url) -> bool:
    """True for clean public GET URLs unlikely to exfiltrate data via URL parameters."""
    parts = _public_address(url)
    return parts is not None and len(parts.query) <= 80 and len(parts.path) <= 200 and all(len(seg) <= 80 for seg in parts.path.split("/"))


def _is_cacheable_fetch(url) -> bool:
    """True when a reviewer-approved web_fetch host can be reused for non-sensitive URLs this session."""
    parts = _public_address(url)
    return parts is not None and len(parts.query) <= 200


def _has_delete_cmd(command: str) -> bool:
    for part in _SEPARATORS.split(command):
        if any(_cmd_name(w) in _DELETE_CMDS for w in _split_tokens(part)):
            return True
    return False


def _split_tokens(part: str, strict: bool = False) -> list[str]:
    """Tokenize one command clause preserving quoted paths (including Windows spaces like Program Files).
    strict: nothing if a quote stays open."""
    tokens, buf, quote = [], [], None
    for ch in part:
        if quote is not None:
            if ch == quote:
                quote = None
            else:
                buf.append(ch)
        elif ch in ('"', "'"):
            quote = ch
        elif ch.isspace():
            if buf:
                tokens.append("".join(buf))
                buf = []
        else:
            buf.append(ch)
    if buf:
        tokens.append("".join(buf))
    return [] if strict and quote is not None else tokens


def _cmd_name(word: str) -> str:
    base = word.replace("\\", "/").rsplit("/", 1)[-1].lower()
    return base[:-4] if base.endswith((".exe", ".cmd", ".bat", ".com")) else base


def _deletes_everything(command) -> bool:
    """Permanent deletion of system/drive/home/broad paths, disk wipes, or database drops."""
    if not isinstance(command, str):
        return False
    if _DATA_WIPE_RE.search(command):
        return True
    normalized = _normalize_command_vars(command)
    for part in _SEPARATORS.split(normalized):
        words = _split_tokens(part)
        if not words:
            continue
        names = [_cmd_name(w) for w in words]
        if any(n in _DISK_WIPE_CMDS or n.startswith("mkfs") for n in names):
            return True
        if (at := next((i for i, n in enumerate(names) if n in _DELETE_CMDS), None)) is not None:
            for raw in words[at + 1:]:
                target = raw.replace("\\", "/")
                if target.lower().startswith(("-path:", "-literalpath:")):
                    target = target.split(":", 1)[1]
                elif (target.startswith("-") or (target.startswith("/") and len(target) == 2 and target[1].isalpha())) \
                        and not (names[at] in ("rm", "rmdir", "shred", "unlink") and target.startswith("/")):
                    continue
                if _EVERYTHING.fullmatch(target):
                    return True
        for i, n in enumerate(names):
            rest = [w.lower() for w in words[i + 1:]]
            if (
                n == "bcdedit"
                or (n == "format" and any(re.fullmatch(r"[a-z]:", w) for w in rest))
                or (n == "cipher" and any(w.startswith("/w") for w in rest))
                or (n in ("vssadmin", "wbadmin", "reg") and "delete" in rest)
                or (n == "dd" and any(w.startswith("of=/dev/") for w in rest))
            ):
                return True
    return False


def _is_high_risk_command(command) -> bool:
    """Destructive or irreversible commands (aligned with Claude Code & Codex safeguards)."""
    if not isinstance(command, str):
        return False
    if _deletes_everything(command) or _PIPE_EXEC_RE.search(command):
        return True
    for part in _SEPARATORS.split(command):
        words = _split_tokens(part)
        if not words:
            continue
        names = [_cmd_name(w) for w in words]
        if any(n in _SYSTEM_ADMIN_CMDS for n in names):
            return True
        for i, n in enumerate(names):
            rest = words[i + 1:]
            lower = [w.lower() for w in rest]
            if n == "git":
                # Skip global options like `git -C dir`
                j = 0
                while j < len(lower) and lower[j].startswith("-"):
                    j += 2 if lower[j] in ("-c", "--git-dir", "--work-tree") else 1
                if j >= len(lower):
                    continue
                sub, args = lower[j], lower[j + 1:]
                if (
                    (sub == "reset" and "--hard" in args)
                    or (sub == "clean" and any(a == "--force" or re.match(r"-(?!-).*f", a) for a in args))
                    or (sub in ("checkout", "restore") and "." in args)
                    or (sub == "push" and any(a in ("-f", "--delete") or a.startswith("--force") for a in args))
                    or (sub == "stash" and ("drop" in args or "clear" in args))
                    or (sub == "branch" and "-D" in rest[j + 1:])
                ):
                    return True
            elif (
                (n == "chmod" and any(a in ("-r", "--recursive") for a in lower) and any("777" in a for a in lower))
                or (n == "sc" and any(a in ("delete", "config") for a in lower))
                or (n == "net" and lower and lower[0] in ("user", "localgroup"))
                or (n == "icacls" and any(a.startswith(("/grant", "/remove", "/deny", "/reset")) for a in lower))
            ):
                return True
    return False


def _command_hits(pattern: str, command) -> bool:
    """Does any part of a command begin like the pattern? Catches `cd x && git
    push`, not somebody who hides it: quotes and variables can spell anything."""
    if not isinstance(command, str):
        return False
    exact = pattern.startswith("=")
    wanted = " ".join(pattern.removeprefix("=").split())
    for part in (command, *_SEPARATORS.split(command)):
        part = " ".join(_ASSIGNMENTS.sub("", part.strip()).split())
        if part == wanted or (not exact and part.startswith(wanted + " ")):
            return True
    return False
