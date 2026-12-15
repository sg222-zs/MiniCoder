"""One conversation behind the page: a `minicoder --serve` child and its event log.

The log is the single source for every browser tab. A tab only remembers which
log it reads (`stream`) and how far it got (`seq`). Live updates, a reload and
a reconnect are then the same operation, "send everything after seq", and no
event has to be buffered per connection (app.py does the sending).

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
import uuid
from collections import deque
from pathlib import Path

from ..background import is_notice
from ..context import ContextManager
from ..events import tool_status
from ..session import read_session
from . import projects

LOG_DIR = Path.home() / ".minicoder" / "web"
_COLORS = re.compile(r"\x1b\[[0-9;]*m")  # with FORCE_COLOR set, rich colors even a pipe
DELTAS = ("text_delta", "reasoning_delta")
# Not `python -m minicoder`: that looks for modules in the current directory
# first, so an openai.py in the project would run here, outside the sandbox.
# -c does the same by putting "" in front of the path, but lets us take it out
# before the first import. (python -P does this too, from 3.11 on.)
LAUNCH = "import sys; sys.path[:] = [p for p in sys.path if p]; from minicoder.cli import main; main()"


def engine_env() -> dict[str, str]:
    env = {**os.environ, "MINICODER_AUTOSAVE": "1"}
    if "PYTHONPATH" in env:
        # an empty or relative entry means the current directory again, and
        # `PYTHONPATH=$PYTHONPATH:/x` easily makes an empty one
        env["PYTHONPATH"] = os.pathsep.join(p for p in env["PYTHONPATH"].split(os.pathsep) if os.path.isabs(p))
    return env


class Engine:
    def __init__(self, command: list[str] | None = None):
        self._command = command or [sys.executable, "-c", LAUNCH, "--serve"]
        self.log: list[dict] = []  # log[i]["seq"] == i + 1
        self.stream = ""  # names this log; a new one means "forget what you have"
        self.session_id: str | None = None
        self.cwd = os.path.realpath(os.getcwd())  # the project: where the child runs
        self.bell = asyncio.Event()  # rings once for every change, see _ring()
        self._proc: asyncio.subprocess.Process | None = None
        self._pump: asyncio.Task | None = None
        self._lock = asyncio.Lock()  # one open() or close() at a time
        self._stopping = False  # the child ends because we asked it to
        self._turn_start = 0  # index in log

    @property
    def running(self) -> bool:
        return self._proc is not None and self._proc.returncode is None

    # -- the child process -----------------------------------------------------------

    async def open(self, session_id: str | None = None, project: str | None = None) -> None:
        """Switch to a saved session, or start a new one in `project` (default:
        where we are). Raises OSError or ValueError, with the current session
        untouched, if the session cannot be read or the folder not be opened."""
        async with self._lock:
            await self._open(session_id, project)

    async def ensure_started(self) -> None:
        """For the first page that connects; later ones join what is there."""
        async with self._lock:
            if not self.stream:
                await self._open(None)

    async def _open(self, session_id: str | None, project: str | None = None) -> None:
        # checked before the current child is stopped, read after it: it
        # may be this very session, with a turn to finish
        if session_id is not None:
            saved = await asyncio.to_thread(read_session, session_id)
            # a conversation goes on where it was held, whatever the page says
            session_id, project = saved.session_id, saved.cwd
        cwd = await asyncio.to_thread(projects.resolve_folder, project or self.cwd)
        await self._stop()
        self.cwd = cwd
        await asyncio.to_thread(projects.touch, cwd)
        history = await asyncio.to_thread(load_history, session_id) if session_id else []
        self.log = [{**e, "seq": i} for i, e in enumerate(history, 1)]
        self.stream = uuid.uuid4().hex
        self.session_id = session_id
        self._ring()
        await self._start(["--resume", session_id] if session_id else [])

    async def _start(self, argv: list[str]) -> None:
        self._proc = await asyncio.create_subprocess_exec(
            *self._command, *argv,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            env=engine_env(), cwd=self.cwd,
            # Ctrl+C in our terminal is for us; we then stop the child in order
            start_new_session=True,
        )
        self._pump = asyncio.create_task(self._pump_events(self._proc))

    async def _pump_events(self, proc) -> None:
        tail: deque[bytes] = deque(maxlen=20)

        async def read_stderr():
            async for line in _lines(proc.stderr):
                tail.append(line)

        errors = asyncio.create_task(read_stderr())
        async for line in _lines(proc.stdout):
            with contextlib.suppress(ValueError):
                self._append(json.loads(line))
        code = await proc.wait()
        # stderr may stay open: processes the child started have inherited it
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(errors, 1)
        for event in closing_events(self.log):
            self._append(event)
        if not self._stopping:
            self._append({"type": "engine_stopped", "code": code,
                          "stderr": _COLORS.sub("", b"\n".join(tail).decode("utf-8", "replace")).strip()})

    async def send(self, command: dict) -> bool:
        if not self.running:
            return False
        try:
            self._proc.stdin.write(json.dumps(command).encode() + b"\n")
            await self._proc.stdin.drain()
        except (OSError, RuntimeError):
            return False
        return True

    async def close(self) -> None:
        async with self._lock:
            await self._stop()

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

    def _ring(self) -> None:
        self.bell.set()
        self.bell = asyncio.Event()

    def _append(self, event: dict) -> None:
        # the child counts from 1 on every start; the log goes on counting
        self.log.append({**event, "seq": len(self.log) + 1})
        if event["type"] == "ready":
            self.session_id = event.get("session_id")
        elif event["type"] == "turn_started":
            self._turn_start = len(self.log) - 1
        elif event["type"] == "turn_finished" and self.session_id:
            save_history(self.session_id, self.log[self._turn_start:])
        self._ring()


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


def save_history(session_id: str, turn: list[dict]) -> None:
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
        with (LOG_DIR / f"{session_id}.jsonl").open("a", encoding="utf-8", errors="replace") as f:
            for event in coalesce(turn):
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
    last = next((m["content"] for m in reversed(kept) if _is_user_text(m)), None)
    if events and (last is None or last in known):
        return events
    return events_from_messages(messages)


def _is_user_text(message: dict) -> bool:
    return message["role"] == "user" and isinstance(message.get("content"), str) and not is_notice(message)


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
            events.append({"type": "turn_started", "turn_id": f"saved_{turn}", "text": text})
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
                           "status": status, "result": text, "duration_ms": None})
    finish()
    return events
