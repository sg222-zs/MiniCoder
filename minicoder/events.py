"""One ordered event stream for everything that happens in a turn.

The REPL prints as it goes, so three callbacks were enough for it. A web page,
an eval script or a test needs more: which call finished and how, what is
waiting for approval, what it cost so far. Agent(on_event=...) reports all of
that as plain dicts (see docs/mini桌面版方案.md section 4):

    turn_started     turn_id, text, and attachments (id, name, kind) if there were any
    attachments_read attachments, with `read`: all, part or failed. The documents
                     that the model was given before its first reply
    text_delta       text
    reasoning_delta  text
    tool_started     call_id, name, arguments
    tool_finished    call_id, name, status, result, duration_ms, and attachments: pictures it opened
    usage            one per model reply: token totals, cost, how full the context is, the
                     share that came from the service's cache (None: not reported), calls by purpose
    images_hidden    model, reason: the model gets a text instead of pictures
    page_checked     url, errors: the page in the browser was loaded again after changes. errors: new ones, or ""
    tasks_changed    tasks: the commands in the background, see BackgroundManager.describe()
    compact_started  the conversation gets too long, or the user wants it shorter, see context.py
    compact_finished status (done, nothing, failed, interrupted), error or None, before and after in tokens,
                     summary: earlier messages are a summary now. Otherwise only old results were cleared
    turn_finished    turn_id, status (done, max_rounds, cut_off, circling, interrupted, error), duration_ms, at (seconds since 1970), usage, and error if there was one.
                     undo: the files it has changed can be taken back; `commands`: also those that commands
                     have changed, or `problem`, why not

serve.py adds its own (ready, approval_requested, ...) to the same stream.

Two promises a client can build on: `seq` grows by one per event, and every
tool_started is followed by exactly one tool_finished before turn_finished,
also when the turn is interrupted or fails.
"""

import contextlib
import re
import threading
import time
from collections import Counter


class EventStream:
    """Numbers events and hands them to `sink` one at a time.

    Tools finish on worker threads, so numbering and sending share one lock.

    `uninterrupted` is for serve.py, whose SIGINT handler raises in the main
    thread. It must not do that just anywhere: halfway through an event it
    would break the protocol. So the handler stays quiet while `shielded` is
    true, and `on_unshield` gives it the chance to raise right afterwards.
    """

    def __init__(self, sink, on_unshield=None):
        self._sink = sink
        self._on_unshield = on_unshield
        self._lock = threading.Lock()
        self._seq = 0
        self._turns = 0
        self._began = 0.0
        self._turn_id: str | None = None  # the turn that has started and not finished
        self._open: dict[str, str] = {}  # call_id -> tool name, started and not finished
        self._shield = 0  # only the main thread touches this

    @property
    def shielded(self) -> bool:
        return self._shield > 0

    @contextlib.contextmanager
    def uninterrupted(self):
        """An interrupt that arrives inside this block is raised at its end."""
        main = threading.current_thread() is threading.main_thread()
        if main:
            self._shield += 1
        try:
            yield
        finally:
            if main:
                self._shield -= 1
        if self._on_unshield is not None:
            self._on_unshield()

    def emit(self, type: str, **fields) -> None:
        with self.uninterrupted(), self._lock:
            self._send(type, fields)

    def begin_turn(self, text: str, **fields) -> None:
        self._turns += 1
        self._turn_id = f"turn_{self._turns}"
        self._began = time.monotonic()
        self.emit("turn_started", turn_id=self._turn_id, text=text, **fields)

    def end_turn(self, status: str, **fields) -> None:
        """Close calls still open, then the turn. Does nothing without an open
        turn, so a caller that is not sure can always call it."""
        with self.uninterrupted(), self._lock:
            if self._turn_id is None:
                return
            for call_id, name in list(self._open.items()):
                self._send("tool_finished", {
                    "call_id": call_id, "name": name,
                    "status": "error" if status == "error" else "interrupted",
                    "result": f"[{status}]", "duration_ms": 0,
                })
            self._send("turn_finished", {"turn_id": self._turn_id, "status": status,
                                         "duration_ms": int((time.monotonic() - self._began) * 1000),
                                         "at": int(time.time()), **fields})
            self._turn_id = None

    def _send(self, type: str, fields: dict) -> None:
        if type == "tool_started":
            self._open[fields["call_id"]] = fields["name"]
        elif type == "tool_finished":
            self._open.pop(fields["call_id"], None)
        self._seq += 1
        self._sink({"seq": self._seq, "type": type, **fields})


_BASH_FAILED = re.compile(
    r"\[exit code: -?\d+\]\Z"
    r"|\AError(: (timed out after|sandbox:|background task not started|bad arguments for) | (running command|executing bash): )"
)


def tool_status(name: str, result: str) -> str:
    """ok, error or denied, read off the result text: tools report failure to
    the model as text and have no separate status. For bash only its own
    markers count, since any command may print a line starting with "Error"."""
    if name == "bash":
        if result.startswith("⚠ Blocked: "):
            return "denied"  # the command blacklist
        return "error" if _BASH_FAILED.search(result) else "ok"
    return "error" if result.startswith(("Error", "Sub-agent error:")) else "ok"


class RunStats:
    """Event sink behind --stats-json: one run as numbers."""

    def __init__(self, model: str):
        self.model = model
        self.turns = 0
        self.tools: Counter = Counter()
        self.status = "error"  # until a turn finishes
        self.usage: dict = {}

    def __call__(self, event: dict) -> None:
        if event["type"] == "usage":
            self.turns += 1
        elif event["type"] == "tool_started":
            self.tools[event["name"]] += 1
        elif event["type"] == "turn_finished":
            self.status = event["status"]
            self.usage = event.get("usage") or {}

    def report(self, goal=None) -> dict:
        exit_ = self.status
        if exit_ == "done" and goal is not None and goal.status in ("blocked", "impossible"):
            exit_ = f"goal_{goal.status}"
        return {
            "model": self.model,
            "prompt_tokens": self.usage.get("prompt_tokens", 0),
            "completion_tokens": self.usage.get("completion_tokens", 0),
            "estimated_cost_usd": self.usage.get("estimated_cost_usd"),
            "assistant_turns": self.turns,
            "tool_calls": dict(self.tools),
            "exit": exit_,
        }
