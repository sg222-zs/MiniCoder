"""One conversation: a child process of pocket_harness.start and its event log.

The log is the single source for every client. A client only remembers which
log it reads (`stream`) and how far it got (`seq`). Live updates, a reload and
a reconnect are then the same operation, "send everything after seq", and no
event has to be buffered per connection (Client in sessions.py does the sending).

Session files hold the model's view of a conversation, which compaction
shortens. So turns are also appended, as events, to
~/.minicoder/web/<session>.jsonl: reopening a session shows all of it. They are
written as the turn goes, at its start and at each call, so that a crash keeps
what the session file keeps too (U6c).
"""

import asyncio
import bisect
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

from .. import session, websearch
from ..attachments import public, typed_text
from ..background import is_notice
from ..browser.chrome import BrowserError
from ..config import API_KEYS
from ..context import ContextManager
from ..effort import choice
from ..events import STOPPED, tool_status
from ..session import read_session
from . import history as recall
from .changes import position

LOG_DIR = Path.home() / ".minicoder" / "web"
_COLORS = re.compile(r"\x1b\[[0-9;]*m")  # some libraries color even a pipe, with FORCE_COLOR set
DELTAS = ("text_delta", "reasoning_delta", "side_delta")
PASSING = ("call_delta", "tasks_said")  # only for the moment: they are in no record
# Not `python -m pocket_harness`: that looks for modules in the current directory
# first, so an openai.py in the project would run here, outside the sandbox.
# -c does the same by putting "" in front of the path, but lets us take it out
# before the first import. (python -P does this too, from 3.11 on.)
LAUNCH = "import sys; sys.path[:] = [p for p in sys.path if p]; from pocket_harness.start import main; main()"


def engine_env(settings: dict[str, str] | None = None) -> dict[str, str]:
    # rules that somebody wrote down should hold without a switch, but 0 turns them off
    env = {"MINICODER_PROJECT_DOC": "1", **os.environ, **(settings or {}), "MINICODER_AUTOSAVE": "1", "MINICODER_UPLOADS": "1",
           "MINICODER_HOST_BROWSER": "1", "MINICODER_HOST_HISTORY": "1", "MINICODER_HOST_HARNESS": "1"}
    # The host is the only process allowed to sign a desktop Tavily request.
    key = env.pop("TAVILY_API_KEY", None)
    env["MINICODER_HOST_SEARCH"] = "1" if key and env.get("MINICODER_SEARCH") == "tavily" else "0"
    if "PYTHONPATH" in env:
        # an empty or relative entry means the current directory again, and
        # `PYTHONPATH=$PYTHONPATH:/x` easily makes an empty one
        env["PYTHONPATH"] = os.pathsep.join(p for p in env["PYTHONPATH"].split(os.pathsep) if os.path.isabs(p))
    return env


class Engine:
    def __init__(self, session_id: str, cwd: str, project: str | None = None, *, command: list[str] | None = None,
                 settings: Callable[[], dict[str, str]] = dict, on_change: Callable[[], None] = lambda: None,
                 model: Callable[[str], str | None] = lambda saved: None,
                 browser: Callable[[str, dict], Awaitable[dict]] | None = None,
                 executor: Callable[[], dict | None] = lambda: None,
                 harness: Callable[[str, dict], Awaitable[dict]] | None = None):
        # isolated: this is the Python of the desktop program, and what the user has for
        # another one, in PYTHONPATH say, is not for it
        isolated = ["-I"] if sys.flags.isolated else []
        self._standard = command is None
        self._command = command or [sys.executable, *isolated, "-c", LAUNCH]
        self._on_change = on_change
        self._settings = settings  # variables for the child, see settings.py
        self._used_settings: dict[str, str] = {}  # those that it has been given
        self._model = model  # (the one a saved conversation had) -> another one, if its service does not have that
        self._browser = browser  # (method, arguments) -> result, for the tools of the child
        self._harness = harness  # the same for the tool pocket_harness, see sessions.py
        self._stale: bool | None = None  # it was busy when the settings changed: renew(force) when the turn is over
        self._executor = executor  # () -> the command that gives the child its second model, or None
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
        self._renewal = asyncio.Lock()  # held while one child ends and the next begins, see send()
        self._stopping = False  # the child ends because we asked it to
        self._mode: tuple[str, bool] | None = None  # (mode, plan mode on) as the child says now
        # what the user has chosen in this conversation: a child that starts again, because the settings
        # have changed or it has crashed, gets it again instead of the default of the settings
        self.chosen_mode: tuple[str, bool] | None = None
        self._begin([])

    def _begin(self, log: list[dict]) -> None:
        self.log = log  # by `seq`, with gaps where the pieces of a text were joined, see _join_turn()
        self.seq = len(log)  # of the last event
        self.stream = uuid.uuid4().hex  # names this log; a new one means "forget what you have"
        self.preview: str | None = next((e["text"] for e in log if e["type"] == "turn_started"), None)
        self.finished = 0  # seq of the last turn that ended while we ran: news for somebody who was not looking
        self.task = None
        self.tasks = 0  # commands that run in the background
        self.task_logs: dict[str, str] = {}  # id -> file with the output
        self._up = self._in_turn = self._compacting = False
        self._sent = 0  # messages that the child has not begun with
        self._approvals: set[str] = set()
        self._questions: set[str] = set()
        self.asks: dict | None = None  # what the user is asked, in short, for a notification: {"name", "about"}
        self.last: dict | None = None  # how the last turn ended, and how its answer begins: {"status", "text"}
        self._turn_start = 0  # index in log
        self._written = 0  # index in log: the events of the turn before it are in the record on disk
        self.before_turn: tuple | None = None  # the position() in the files when the last turn began

    @property
    def running(self) -> bool:
        return self._proc is not None and self._proc.returncode is None

    @property
    def status(self) -> str:
        if not self.running:
            return "stopped" if self._proc is not None else "starting"
        if self._approvals or self._questions:
            return "waiting"  # for the user
        return "running" if self._in_turn or self._compacting or self._sent else "idle" if self._up else "starting"

    @property
    def busy(self) -> bool:
        return self.status in ("running", "waiting")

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
            if closing := closing_events(history):  # we have stopped along with it, in a turn
                await asyncio.to_thread(save_history, self.session_id, closing)
                history += closing
            self._begin([{**e, "seq": i} for i, e in enumerate(history, 1)])
            self._used_settings = self._settings()
            env = engine_env(self._used_settings)
            self._search_enabled = env["MINICODER_HOST_SEARCH"] == "1"
            key = next((env[k] for k in API_KEYS if env.get(k)), None) if self._standard else None
            if key:
                # Pass this once down the private pipe. Do not put it in argv or
                # the child's initial environment, which procfs can expose.
                env.update(dict.fromkeys(API_KEYS, ""))
                argv.append("--host-key")
            self._proc = await asyncio.create_subprocess_exec(
                # if we are killed, a turn must not go on with nobody looking
                *self._command, "--stop-at-eof", *argv,
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                env={**env, "MINICODER_HOST_PROJECT": self.project}, cwd=self.cwd,
                # Ctrl+C in our terminal is for us; we then stop the child in order
                start_new_session=True,
            )
            if key:
                self._proc.stdin.write(json.dumps(key).encode() + b"\n")
            self._pump = asyncio.create_task(self._pump_events(self._proc))
            if self.chosen_mode is not None:  # read after its ready, like anything else that it is sent
                mode, plan = self.chosen_mode
                await self._tell({"type": "set_mode", "mode": mode})
                if plan:
                    await self._tell({"type": "set_mode", "mode": "plan"})
            if (executor := self._executor()) is not None:
                await self._tell(executor)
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
                if event["type"] in ("browser_request", "search_request", "history_request", "harness_request"):  # for us, not for the log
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
            if event.get("type") == "history_request":
                scope = self.task["id"] if self.task else None
                secrets = [self._used_settings.get(k) or os.getenv(k) for k in (*API_KEYS, "TAVILY_API_KEY")]
                rows = await asyncio.to_thread(lookup, self.session_id, self.log.copy(), scope, event["arguments"], secrets)
                reply["result"] = {"rows": rows}
            elif event.get("type") == "harness_request":
                if self._harness is None:
                    raise BrowserError("this can only be done in the desktop program")
                reply["result"] = await self._harness(event["method"], event["arguments"])
            elif event.get("type") == "search_request":
                if not self._search_enabled or event.get("method") != "tavily":
                    raise BrowserError("Search is not enabled for this task")
                reply["result"] = {"hits": await asyncio.to_thread(_search, event["arguments"])}
            elif self._browser is not None:
                reply["result"] = await self._browser(event["method"], event["arguments"])
            else:
                raise BrowserError("there is no browser here")
        except BrowserError as e:
            reply["error"] = str(e)
        except Exception as e:  # noqa: BLE001 -- the child waits for an answer
            reply["error"] = f"{type(e).__name__}: {e}"
        with contextlib.suppress(OSError, RuntimeError):  # it may have ended
            proc.stdin.write(json.dumps(reply).encode() + b"\n")
            await proc.stdin.drain()

    async def send(self, command: dict) -> bool:
        """False: there is no child. While one takes the place of another, this waits for the new one:
        the old one would take the message along into its end, and nobody would hear of it."""
        if self._renewal.locked():
            async with self._renewal:
                pass
        return await self._tell(command)

    async def _tell(self, command: dict) -> bool:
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

    def _renew_if_stale(self) -> None:
        """What was changed while it was busy holds from the next message on, not only when it is opened again."""
        if self._stale is not None and self.running and not (self.tasks or self.busy):
            force, self._stale = self._stale, None
            task = asyncio.create_task(self.renew(force))
            self._browsing.add(task)
            task.add_done_callback(self._browsing.discard)

    def up_to_date(self) -> None:
        """The child has been told of the new settings, so renew() need not start it again."""
        self._used_settings = self._settings()

    async def renew(self, force: bool = False) -> bool:
        """Start again if the settings are not those the child was given, or if something else
        is different (force). The conversation goes on. False: not now, since it is busy. Then it
        does so when the turn is over and nothing runs in the background."""
        if self._proc is None or (not force and self._settings() == self._used_settings):
            return True
        async with self._renewal:
            if self.tasks or self.busy:
                self._stale = force or bool(self._stale)
                return False
            self._stale = None
            await self.close()
            await self.start()
            return True

    async def _stop(self) -> None:
        if self._proc is None:
            return
        self._stopping = True
        await self._tell({"type": "shutdown"})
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
        if event["type"] == "turn_started":
            self._join_turn()  # the one before
        self.seq += 1
        self.log.append({**event, "seq": self.seq})
        kind = event["type"]
        if kind in ("ready", "turn_started", "task_closed", "task_updated") or ("task" in event and kind in ("turn_finished", "usage")):
            self.task = event.get("task")
        elif kind == "turn_finished" and self.task:
            self.task = {**self.task, "status": "attention"}
        if kind == "rewound":
            self.task = None
        if kind == "ready":
            self._up = True
            self._mode = (event.get("mode", "review"), bool(event.get("plan_mode")))
        elif kind in ("mode_changed", "plan_mode_changed") and self._mode is not None:
            mode, plan = self._mode
            self._mode = self.chosen_mode = (event["mode"], plan) if kind == "mode_changed" else (mode, event["enabled"])
        elif kind == "turn_started":
            self._in_turn = True
            self._sent = max(0, self._sent - 1)
            self._turn_start = self._written = len(self.log) - 1
            if self.preview is None:
                self.preview = event["text"]
            self._write_turn()
        elif kind in ("message_refused", "message_added", "message_withdrawn"):  # each one that was sent ends up so once
            self._sent = max(0, self._sent - 1)
            if kind == "message_added" and self._in_turn:
                self._write_turn()
        elif kind == "approval_requested":
            self._approvals.add(event["request_id"])
            self.asks = {"name": event["name"], "about": _short(event["arguments"])}
        elif kind == "approval_resolved":
            self._approvals.discard(event["request_id"])
        elif kind == "question_requested":
            self._questions.add(event["request_id"])
            self.asks = {"name": "ask_user", "about": _line(next((q.get("question", "") for q in event["questions"]), ""))}
        elif kind == "question_resolved":
            self._questions.discard(event["request_id"])
        elif kind in ("tool_started", "tool_finished") and self._in_turn:
            self._write_turn()
        elif kind == "turn_finished":
            self._in_turn = False
            self.finished = self.seq
            self.last = {"status": event["status"], "text": _line(event.get("error") or self._answer())}
            self.used = time.monotonic()
            self._write_turn()
        elif kind in ("compact_started", "compact_finished"):
            self._compacting = kind == "compact_started"
            if kind == "compact_finished" and event["status"] == "done" and not self._in_turn:
                save_history(self.session_id, [self.log[-1]])
        elif kind in ("rewound", "turn_undone") or (kind == "memory_saved" and not self._in_turn):  # between two turns, but the next reader has to know
            save_history(self.session_id, [self.log[-1]])
        elif kind == "session_saved":
            self.tasks = event.get("tasks", 0)
            self._renew_if_stale()  # not at turn_finished: the turn has to be saved first
        elif kind == "tasks_changed":
            self.tasks = sum(t["status"] == "running" for t in event["tasks"])
            if not self._in_turn:
                self._renew_if_stale()
            # those that have ended stay readable: the page keeps listing them (until the engine ends)
            self.task_logs |= {t["id"]: t["log"] for t in event["tasks"] if t.get("log")}
        elif kind == "engine_stopped":
            if self.task and self.task["status"] == "running":
                self.task = {**self.task, "status": "attention"}
            self._sent = 0
            self._compacting = False
        self._on_change()

    def _answer(self) -> str:
        """The last thing that the model has said in this turn."""
        said = []
        for e in reversed(self.log):
            if e["type"] == "text_delta":
                said.append(e["text"])
            elif said or e["type"] == "turn_started":
                break
        return "".join(reversed(said))

    def since(self, after: int) -> list[dict] | None:
        """The events that a client which has read up to `after` does not have yet. None: it stopped
        in the middle of a text that was joined since, so it has to start over."""
        at = bisect.bisect_right(self.log, after, key=lambda e: e["seq"])
        return self.log[at:] if after == (self.log[at - 1]["seq"] if at else 0) else None

    def _join_turn(self) -> None:
        """A reply comes in thousands of pieces, and as events of their own they take many times the
        memory of their text. When the next turn begins, everybody who looks on has read them."""
        self.log[self._turn_start:] = coalesce(self.log[self._turn_start:])

    def _write_turn(self) -> None:
        """What the running turn has added to the log since the last time goes into the record."""
        save_history(self.session_id, self.log[self._written:])
        self._written = len(self.log)


def _line(text: str, longest: int = 140) -> str:
    """The first line that says something, without the marks of Markdown."""
    line = next((found for line in str(text).splitlines() if (found := " ".join(re.sub(r"^[\s>#|]+|[*`]+|^\s*[-=]{3,}\s*$", "", line).split()))), "")
    return line if len(line) <= longest else line[:longest - 1] + "…"


def _short(arguments: dict) -> str:
    """What a call is about."""
    return _line(next((v for k in ("command", "file_path", "url", "text", "name") if isinstance(v := arguments.get(k), str) and v), ""))


def _search(arguments):
    """One fixed service and operation. Never accept a URL, headers or credentials from the engine."""
    if not isinstance(arguments, dict) or set(arguments) != {"query", "count"}:
        raise ValueError("Invalid search parameters")
    query, count = arguments["query"], arguments["count"]
    key = os.environ.get("TAVILY_API_KEY", "").strip()
    if not key or type(count) is not int or not 1 <= count <= 20 or not isinstance(query, str) or not 1 <= len(query) <= 4096:
        raise ValueError("Search unavailable or outside limits")
    try:
        hits = websearch.tavily(query, count, key)
    except Exception:  # noqa: BLE001 -- never forward a provider error containing its key
        raise ValueError("Search service unavailable") from None
    return [{k: v.replace(key, "[redacted]") for k, v in vars(hit).items()} for hit in hits[:count]]


async def _lines(stream):
    """Like `async for line in stream`, without its limit on the line length."""
    rest: list[bytes] = []  # a picture is one line of megabytes: joined once, not with every piece of it
    while chunk := await stream.read(1 << 16):
        first, *lines = chunk.split(b"\n")
        rest.append(first)
        for line in lines:
            yield b"".join(rest)
            rest = [line]
    if any(rest):
        yield b"".join(rest)


def coalesce(events: list[dict]) -> list[dict]:
    """Join neighbouring deltas. Each keeps the seq of its last part, so
    "everything after seq" still works for whoever receives the result."""
    merged = []
    for kind, group in itertools.groupby(events, key=lambda e: e["type"]):
        group = list(group)
        if kind in DELTAS:
            merged.append({**group[-1], "text": "".join(e["text"] for e in group)})
        elif kind in PASSING:
            merged.append(group[-1])
        else:
            merged += group
    return merged


def closing_events(log: list[dict]) -> list[dict]:
    """What a child that crashed could not say any more, so that no page
    waits for an approval or a turn that nobody will finish."""
    turn, calls, approvals, questions = None, {}, {}, {}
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
        elif kind == "question_requested":
            questions[e["request_id"]] = e
        elif kind == "question_resolved":
            questions.pop(e["request_id"], None)
    if turn is None:
        return []
    return [
        *({"type": "approval_resolved", "request_id": i, "decision": "interrupted"} for i in approvals),
        *({"type": "question_resolved", "request_id": i, "status": "interrupted", "answers": {}} for i in questions),
        *({"type": "tool_finished", "call_id": i, "name": e["name"], "status": "interrupted",
           "result": "[the engine stopped]", "duration_ms": 0} for i, e in calls.items()),
        {"type": "turn_finished", "turn_id": turn, "status": "error", "error": "the engine stopped unexpectedly"},
    ]


# -- history on disk ---------------------------------------------------------------------


def session_paths(session_id: str) -> list[Path]:
    """What goes when the conversation is deleted, see session.delete_session()."""
    return [LOG_DIR / f"{session_id}{suffix}" for suffix in (".jsonl", ".service", ".effort", ".executor", ".past")]


session.STORES.append(session_paths)


def _past(session_id):
    path = LOG_DIR / f"{session_id}.past"
    if path.is_file():
        with path.open(encoding="utf-8") as stream:
            for line in stream:
                yield json.loads(line)


def lookup(session_id, events, scope, arguments, secrets=()):
    return recall.search(events, scope, arguments, _past(session_id), secrets)


def inherit_history(saved, new, prefix, archived):
    """A branch owns its events. Copy pre-summary excerpts only up to a verified boundary."""
    save_history(new, events_from_messages(prefix))
    if not ContextManager.has_summary_prefix(saved.messages):
        return
    if archived is None:
        first = next((m for m in saved.messages[2:] if _is_user_text(m)), None)
        anchor = (first or saved.messages[0]).get("source_id")
        archived = []
        if anchor:
            events = recall.visible(load_history(saved.session_id))
            matches = [i for i, e in enumerate(events) if e["type"] in recall.INPUTS
                       and e.get("message_id", e.get("id")) == anchor]
            if len(matches) == 1:  # never guess from text, which may repeat
                end = matches[0]
                if first is None:
                    end = next((i for i in range(end + 1, len(events)) if events[i]["type"] in recall.INPUTS), len(events))
                archived = events[:end]
    rows = recall.records(archived, None)
    with (LOG_DIR / f"{new}.past").open("x", encoding="utf-8") as stream:
        for row in itertools.chain(_past(saved.session_id), rows):
            stream.write(json.dumps({**row, "origin": "ancestor"}, ensure_ascii=False) + "\n")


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


def executor_of(session_id: str) -> dict | None:
    """{"provider", "model"}: the second model that the user has chosen for this conversation, see orchestrator.py"""
    try:
        found = json.loads((LOG_DIR / f"{session_id}.executor").read_text(encoding="utf-8"))
        return found if isinstance(found, dict) and all(isinstance(found.get(k), str) for k in ("provider", "model")) else None
    except (OSError, ValueError):
        return None


def set_executor(session_id: str, chosen: dict | None) -> None:
    with contextlib.suppress(OSError):
        LOG_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
        file = LOG_DIR / f"{session_id}.executor"
        if chosen is None:
            file.unlink(missing_ok=True)
        else:
            file.write_text(json.dumps(chosen), encoding="utf-8")


def save_history(session_id: str, turn: list[dict]) -> None:
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
        with (LOG_DIR / f"{session_id}.jsonl").open("a", encoding="utf-8", errors="replace") as f:
            for event in coalesce([e for e in turn if not e["type"].startswith("side_") and e["type"] not in PASSING]):  # those are not part of the conversation
                f.write(json.dumps(event, ensure_ascii=False) + "\n")
    except OSError:
        pass  # the session file still has the conversation; only details are lost


def load_history(session_id: str) -> list[dict]:
    """The events of a session: our own record if it is complete, otherwise
    rebuilt from the messages (sessions that began or went on in the old command line,
    which wrote no events: kept for those that users still have)."""
    messages = read_session(session_id).messages
    events = []
    try:
        for line in (LOG_DIR / f"{session_id}.jsonl").read_text(encoding="utf-8").split("\n"):
            if line:
                events.append(json.loads(line))
    except (OSError, ValueError):
        events = []
    known = {e.get("text") for e in events if e["type"] in ("turn_started", "message_added")}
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
        if "pins" in messages[0]:
            events.append({"type": "pins_changed", "pins": list(messages[0]["pins"].values())})
        events.append({"type": "history_cut"})  # older turns survive only as a summary for the model
        messages = messages[2:]
    for m in messages:
        text = m.get("content") if isinstance(m.get("content"), str) else ""
        if _is_user_text(m) and m.get("added") and turn:  # sent while the turn ran, see Agent._deliver_messages
            events.append({"type": "message_added", "id": m.get("source_id"), "text": typed_text(m), **_attached(m)})
        elif _is_user_text(m):
            finish()
            turn += 1
            events.append({"type": "turn_started", "turn_id": f"saved_{turn}", "text": typed_text(m), **_attached(m),
                           **({"message_id": m["source_id"]} if m.get("source_id") else {}),
                           **({"task_scope": m["task_scope"]} if m.get("task_scope") else {})})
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
            status = "interrupted" if text in ("[interrupted]", STOPPED) else tool_status(name, text)
            events.append({"type": "tool_finished", "call_id": m["tool_call_id"], "name": name,
                           "status": status, "result": text, "duration_ms": None, **_attached(m)})
        if "pins" in m and _is_user_text(m):
            events.append({"type": "pins_changed", "pins": list(m["pins"].values())})
    finish()
    return events
