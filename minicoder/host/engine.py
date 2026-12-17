"""One conversation: a `minicoder --serve` child and its event log.

The log is the single source for every client. A client only remembers which
log it reads (`stream`) and how far it got (`seq`). Live updates, a reload and
a reconnect are then the same operation, "send everything after seq", and no
event has to be buffered per connection (Client in sessions.py does the sending).

Session files hold the model's view of a conversation, which compaction
shortens. So finished turns are also appended, as events, to
~/.minicoder/web/<session>.jsonl: reopening a session shows all of it.
"""

import asyncio
import contextlib
import itertools
import json
import os
import re
import sys
import time
import uuid
from collections import deque
from collections.abc import Awaitable, Callable
from pathlib import Path

from ..attachments import public, typed_text
from ..background import is_notice
from ..browser.chrome import BrowserError
from ..context import ContextManager
from ..effort import choice
from ..events import tool_status
from ..session import read_session
from .changes import position

LOG_DIR = Path.home() / ".minicoder" / "web"
_COLORS = re.compile(r"\x1b\[[0-9;]*m")  # with FORCE_COLOR set, rich colors even a pipe
DELTAS = ("text_delta", "reasoning_delta", "side_delta")
# Not `python -m minicoder`: that looks for modules in the current directory
# first, so an openai.py in the project would run here, outside the sandbox.
# -c does the same by putting "" in front of the path, but lets us take it out
# before the first import. (python -P does this too, from 3.11 on.)
LAUNCH = "import sys; sys.path[:] = [p for p in sys.path if p]; from minicoder.cli import main; main()"


def engine_env(settings: dict[str, str] | None = None) -> dict[str, str]:
    # rules that somebody wrote down should hold without a switch, but 0 turns them off
    env = {"MINICODER_PROJECT_DOC": "1", **os.environ, **(settings or {}), "MINICODER_AUTOSAVE": "1", "MINICODER_UPLOADS": "1",
           "MINICODER_HOST_BROWSER": "1"}
    if "PYTHONPATH" in env:
        # an empty or relative entry means the current directory again, and
        # `PYTHONPATH=$PYTHONPATH:/x` easily makes an empty one
        env["PYTHONPATH"] = os.pathsep.join(p for p in env["PYTHONPATH"].split(os.pathsep) if os.path.isabs(p))
    return env


class Engine:
    def __init__(self, session_id: str, cwd: str, project: str | None = None, *, command: list[str] | None = None,
                 settings: Callable[[], dict[str, str]] = dict, on_change: Callable[[], None] = lambda: None,
                 model: Callable[[str], str | None] = lambda saved: None,
                 browser: Callable[[str, dict], Awaitable[dict]] | None = None):
        # isolated: this is the Python of the desktop program, and what the user has for
        # another one, in PYTHONPATH say, is not for it
        isolated = ["-I"] if sys.flags.isolated else []
        self._command = command or [sys.executable, *isolated, "-c", LAUNCH, "--serve"]
        self._on_change = on_change
        self._settings = settings  # variables for the child, see settings.py
        self._used_settings: dict[str, str] = {}  # those that it has been given
        self._model = model  # (the one a saved conversation had) -> another one, if its service does not have that
        self._browser = browser  # (method, arguments) -> result, for the tools of the child
        self._browsing: set[asyncio.Task] = set()
        self.provider: str | None = None  # where the model comes from, see providers.py
        self.session_id = session_id
        self.cwd = cwd  # where the child runs
        self.project = project or cwd  # where it belongs: not the same in a worktree
        self.watchers = 0  # clients that show it, see sessions.py
        self.used = time.monotonic()
        self._proc: asyncio.subprocess.Process | None = None
        self._pump: asyncio.Task | None = None
        self._lock = asyncio.Lock()  # one start() or close() at a time
        self._stopping = False  # the child ends because we asked it to
        self._begin([])

    def _begin(self, log: list[dict]) -> None:
        self.log = log  # log[i]["seq"] == i + 1
        self.stream = uuid.uuid4().hex  # names this log; a new one means "forget what you have"
        self.preview: str | None = next((e["text"] for e in log if e["type"] == "turn_started"), None)
        self.finished = 0  # seq of the last turn that ended while we ran: news for somebody who was not looking
        self.tasks = 0  # commands that run in the background
        self.task_logs: dict[str, str] = {}  # id -> file with the output
        self._up = self._in_turn = self._compacting = False
        self._sent = 0  # messages that the child has not begun with
        self._approvals: set[str] = set()
        self._turn_start = 0  # index in log
        self.before_turn: tuple | None = None  # the position() in the files when the last turn began

    @property
    def running(self) -> bool:
        return self._proc is not None and self._proc.returncode is None

    @property
    def status(self) -> str:
        if not self.running:
            return "stopped" if self._proc is not None else "starting"
        if self._approvals:
            return "waiting"  # for the user
        return "running" if self._in_turn or self._compacting or self._sent else "idle" if self._up else "starting"

    @property
    def empty(self) -> bool:
        """Nothing was ever said here."""
        return self.preview is None and not self._sent

    # -- the child process -----------------------------------------------------------

    async def start(self) -> None:
        """Does nothing if it runs already. Raises OSError or ValueError."""
        async with self._lock:
            if self.running:
                return
            await self._stop()  # it has crashed, but its last words may still be on their way
            try:
                history = await asyncio.to_thread(load_history, self.session_id)
                argv = ["--resume", self.session_id]
                model = self._model((await asyncio.to_thread(read_session, self.session_id)).model)
                if model:
                    argv += ["--model", model]
            except FileNotFoundError:  # new, or it ended before its first turn did
                (LOG_DIR / f"{self.session_id}.jsonl").unlink(missing_ok=True)
                history, argv = [], ["--session-id", self.session_id]
            self._begin([{**e, "seq": i} for i, e in enumerate(history, 1)])
            self._used_settings = self._settings()
            self._proc = await asyncio.create_subprocess_exec(
                # if we are killed, a turn must not go on with nobody looking
                *self._command, "--stop-at-eof", *argv,
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                env=engine_env(self._used_settings), cwd=self.cwd,
                # Ctrl+C in our terminal is for us; we then stop the child in order
                start_new_session=True,
            )
            self._pump = asyncio.create_task(self._pump_events(self._proc))
            self._on_change()

    async def _pump_events(self, proc) -> None:
        tail: deque[bytes] = deque(maxlen=20)

        async def read_stderr():
            async for line in _lines(proc.stderr):
                tail.append(line)

        errors = asyncio.create_task(read_stderr())
        async for line in _lines(proc.stdout):
            with contextlib.suppress(ValueError):
                event = json.loads(line)
                if event["type"] == "browser_request":  # for us, not for the log
                    task = asyncio.create_task(self._browse(proc, event))
                    self._browsing.add(task)
                    task.add_done_callback(self._browsing.discard)
                else:
                    self._append(event)
        code = await proc.wait()
        # stderr may stay open: processes the child started have inherited it
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(errors, 1)
        for event in closing_events(self.log):
            self._append(event)
        if not self._stopping:
            self._append({"type": "engine_stopped", "code": code,
                          "stderr": _COLORS.sub("", b"\n".join(tail).decode("utf-8", "replace")).strip()})
        self._on_change()  # also if it said nothing: its status is another one

    async def _browse(self, proc, event: dict) -> None:
        reply = {"type": "browser_response", "request_id": event["request_id"]}
        try:
            if self._browser is None:
                raise BrowserError("there is no browser here")
            reply["result"] = await self._browser(event["method"], event["arguments"])
        except BrowserError as e:
            reply["error"] = str(e)
        except Exception as e:  # noqa: BLE001 -- the child waits for an answer
            reply["error"] = f"{type(e).__name__}: {e}"
        with contextlib.suppress(OSError, RuntimeError):  # it may have ended
            proc.stdin.write(json.dumps(reply).encode() + b"\n")
            await proc.stdin.drain()

    async def send(self, command: dict) -> bool:
        if not self.running:
            return False
        self.used = time.monotonic()
        if command.get("type") == "user_message":
            first = self.status == "idle" or self.status == "starting"
            self._sent += 1
            self._on_change()
            if first:  # while nothing runs, so the files stay as they are
                self.before_turn = await asyncio.to_thread(position, self.session_id)
        try:
            self._proc.stdin.write(json.dumps(command).encode() + b"\n")
            await self._proc.stdin.drain()
        except (OSError, RuntimeError):
            return False
        return True

    async def close(self) -> None:
        async with self._lock:
            await self._stop()

    def up_to_date(self) -> None:
        """The child has been told of the new settings, so renew() need not start it again."""
        self._used_settings = self._settings()

    async def renew(self, force: bool = False) -> bool:
        """Start again if the settings are not those the child was given, or if something else
        is different (force). The conversation goes on. False: not now, since it is busy."""
        if self._proc is None or (not force and self._settings() == self._used_settings):
            return True
        if self.tasks or self.status in ("running", "waiting"):
            return False
        await self.close()
        await self.start()
        return True

    async def _stop(self) -> None:
        if self._proc is None:
            return
        self._stopping = True
        await self.send({"type": "shutdown"})
        # shutdown interrupts the turn and saves it; the rest is for a child that hangs
        for give_up in (self._proc.terminate, self._proc.kill, None):
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(asyncio.shield(self._pump), 8)
                break
            if give_up is not None:
                with contextlib.suppress(ProcessLookupError):
                    give_up()
        self._proc = None
        self._stopping = False

    # -- the log -----------------------------------------------------------------------

    def _append(self, event: dict) -> None:
        # the child counts from 1 on every start; the log goes on counting
        self.log.append({**event, "seq": len(self.log) + 1})
        kind = event["type"]
        if kind == "ready":
            self._up = True
        elif kind == "turn_started":
            self._in_turn = True
            self._sent = max(0, self._sent - 1)
            self._turn_start = len(self.log) - 1
            if self.preview is None:
                self.preview = event["text"]
        elif kind in ("message_refused", "error"):
            self._sent = max(0, self._sent - 1)
        elif kind == "approval_requested":
            self._approvals.add(event["request_id"])
        elif kind == "approval_resolved":
            self._approvals.discard(event["request_id"])
        elif kind == "turn_finished":
            self._in_turn = False
            self.finished = len(self.log)
            self.used = time.monotonic()
            save_history(self.session_id, self.log[self._turn_start:])
        elif kind in ("compact_started", "compact_finished"):
            self._compacting = kind == "compact_started"
            if kind == "compact_finished" and event["status"] == "done" and not self._in_turn:
                save_history(self.session_id, [self.log[-1]])
        elif kind in ("rewound", "turn_undone"):  # between two turns, but the next reader has to know
            save_history(self.session_id, [self.log[-1]])
        elif kind == "session_saved":
            self.tasks = event.get("tasks", 0)
        elif kind == "tasks_changed":
            self.tasks = sum(t["status"] == "running" for t in event["tasks"])
            self.task_logs = {t["id"]: t["log"] for t in event["tasks"]}
        elif kind == "engine_stopped":
            self._sent = 0
            self._compacting = False
        self._on_change()


async def _lines(stream):
    """Like `async for line in stream`, without its limit on the line length."""
    rest = b""
    while chunk := await stream.read(1 << 16):
        *lines, rest = (rest + chunk).split(b"\n")
        for line in lines:
            yield line
    if rest:
        yield rest


def coalesce(events: list[dict]) -> list[dict]:
    """Join neighbouring deltas. Each keeps the seq of its last part, so
    "everything after seq" still works for whoever receives the result."""
    merged = []
    for kind, group in itertools.groupby(events, key=lambda e: e["type"]):
        group = list(group)
        if kind in DELTAS:
            merged.append({**group[-1], "text": "".join(e["text"] for e in group)})
        else:
            merged += group
    return merged


def closing_events(log: list[dict]) -> list[dict]:
    """What a child that crashed could not say any more, so that no page
    waits for an approval or a turn that nobody will finish."""
    turn, calls, approvals = None, {}, {}
    for e in log:
        kind = e["type"]
        if kind == "turn_started":
            turn = e["turn_id"]
        elif kind == "turn_finished":
            turn = None
        elif kind == "tool_started":
            calls[e["call_id"]] = e
        elif kind == "tool_finished":
            calls.pop(e["call_id"], None)
        elif kind == "approval_requested":
            approvals[e["request_id"]] = e
        elif kind == "approval_resolved":
            approvals.pop(e["request_id"], None)
    if turn is None:
        return []
    return [
        *({"type": "approval_resolved", "request_id": i, "decision": "interrupted"} for i in approvals),
        *({"type": "tool_finished", "call_id": i, "name": e["name"], "status": "interrupted",
           "result": "[the engine stopped]", "duration_ms": 0} for i, e in calls.items()),
        {"type": "turn_finished", "turn_id": turn, "status": "error", "error": "the engine stopped unexpectedly"},
    ]


# -- history on disk ---------------------------------------------------------------------


def service_of(session_id: str) -> str | None:
    """The service that the user has chosen for this conversation, not just the one in use."""
    try:
        return (LOG_DIR / f"{session_id}.service").read_text(encoding="utf-8").strip() or None
    except (OSError, ValueError):
        return None


def set_service(session_id: str, provider: str) -> None:
    with contextlib.suppress(OSError):  # then it holds until the conversation is closed
        LOG_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
        (LOG_DIR / f"{session_id}.service").write_text(provider, encoding="utf-8")


def effort_of(session_id: str) -> str | None:
    """How long the model thinks in this conversation, if the user has chosen that for it."""
    try:
        return choice((LOG_DIR / f"{session_id}.effort").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def set_effort(session_id: str, effort: str) -> None:
    with contextlib.suppress(OSError):
        LOG_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
        (LOG_DIR / f"{session_id}.effort").write_text(effort, encoding="utf-8")


def save_history(session_id: str, turn: list[dict]) -> None:
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
        with (LOG_DIR / f"{session_id}.jsonl").open("a", encoding="utf-8", errors="replace") as f:
            for event in coalesce([e for e in turn if not e["type"].startswith("side_")]):  # those are not part of the conversation
                f.write(json.dumps(event, ensure_ascii=False) + "\n")
    except OSError:
        pass  # the session file still has the conversation; only details are lost


def load_history(session_id: str) -> list[dict]:
    """The events of a session: our own record if it is complete, otherwise
    rebuilt from the messages (sessions that began or went on in the REPL)."""
    messages = read_session(session_id).messages
    events = []
    try:
        for line in (LOG_DIR / f"{session_id}.jsonl").read_text(encoding="utf-8").split("\n"):
            if line:
                events.append(json.loads(line))
    except (OSError, ValueError):
        events = []
    known = {e.get("text") for e in events if e["type"] == "turn_started"}
    # a message we have no turn for means the session went on elsewhere. None
    # at all means nothing: compaction may have removed them
    kept = messages[2:] if ContextManager.has_summary_prefix(messages) else messages
    last = next((typed_text(m) for m in reversed(kept) if _is_user_text(m)), None)
    if events and (last is None or last in known):
        return events
    return events_from_messages(messages)


def _is_user_text(message: dict) -> bool:
    return message["role"] == "user" and isinstance(message.get("content"), str) and not is_notice(message)


def _attached(message: dict) -> dict:
    return {"attachments": public(message["attachments"])} if message.get("attachments") else {}


def events_from_messages(messages: list[dict]) -> list[dict]:
    events: list[dict] = []
    names: dict[str, str] = {}
    turn = 0

    def finish():
        if turn:
            events.append({"type": "turn_finished", "turn_id": f"saved_{turn}", "status": "done"})

    if ContextManager.has_summary_prefix(messages):
        events.append({"type": "history_cut"})  # older turns survive only as a summary for the model
        messages = messages[2:]
    for m in messages:
        text = m.get("content") if isinstance(m.get("content"), str) else ""
        if _is_user_text(m):
            finish()
            turn += 1
            events.append({"type": "turn_started", "turn_id": f"saved_{turn}", "text": typed_text(m), **_attached(m)})
        elif m["role"] == "assistant":
            if text:
                events.append({"type": "text_delta", "text": text})
            for call in m.get("tool_calls") or []:
                try:
                    name, arguments = call["function"]["name"], json.loads(call["function"]["arguments"])
                except (KeyError, TypeError, ValueError):
                    continue
                names[call.get("id")] = name
                events.append({"type": "tool_started", "call_id": call.get("id"), "name": name, "arguments": arguments})
        elif m["role"] == "tool" and m.get("tool_call_id") in names:
            name = names[m["tool_call_id"]]
            status = "interrupted" if text == "[interrupted]" else tool_status(name, text)
            events.append({"type": "tool_finished", "call_id": m["tool_call_id"], "name": name,
                           "status": status, "result": text, "duration_ms": None, **_attached(m)})
    finish()
    return events
