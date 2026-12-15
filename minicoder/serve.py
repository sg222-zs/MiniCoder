"""minicoder --serve: the agent as a child process that speaks JSON lines.

One command per line on stdin, one event per line on stdout (events.py lists
the events of a turn). The web UI, tests and scripts all drive the same
engine this way; `echo '{"type": "user_message", "text": "hi"}' | minicoder
--serve` is already a complete client.

    {"type": "user_message", "text": "..."}        queued, one turn after another
    {"type": "approval_response", "request_id": "...", "decision": "once|always|deny"}
    {"type": "interrupt"}                          stop the running turn
    {"type": "set_plan_mode", "enabled": true}     at once, also mid-turn
    {"type": "set_mode", "mode": "review|auto|full"}   from the next tool call on
    {"type": "set_model", "model": "..."}          from the next model call on
    {"type": "undo"}                               after the turns queued before it
    {"type": "shutdown"}                           interrupt, then exit

The end of stdin means "no more commands": queued turns still run, approvals
are denied since nobody can answer them any more, then the process exits.

The agent loop is synchronous, so it runs on the main thread while a second
thread reads stdin. Stopping a turn has to reach three kinds of waiting:
- the main thread, wherever it is (model stream, tool, approval): a SIGINT
  that raises KeyboardInterrupt there, the path Ctrl+C already takes
- worker threads, which never receive signals: they call check() between steps
- commands that are running: InterruptibleRunner kills them
"""

import contextlib
import itertools
import json
import os
import queue
import signal
import sys
import threading
from pathlib import Path

from .checkpoints import pending, undo
from .events import EventStream
from .permissions import MODES
from .tools.edit import unified_diff

PROTOCOL_VERSION = 1
DECISIONS = ("once", "always", "deny")


def claim_stdio():
    """Take stdin and stdout for the protocol; return them as binary files.

    Everything else that uses the standard descriptors, child processes
    included, then reads an empty stdin and prints to stderr. One stray
    print() on stdout would break the client's parser, and a command like
    `cat` would eat the next message.
    """
    sys.stdout.flush()
    reader = os.fdopen(os.dup(0), "rb")
    writer = os.fdopen(os.dup(1), "wb")
    null = os.open(os.devnull, os.O_RDONLY)
    os.dup2(null, 0)
    os.close(null)
    os.dup2(2, 1)
    return reader, writer


class Server:
    """One agent, one client. Build it first: the agent needs its `events`
    and, for consent, its `ask`. Then hand the agent to run()."""

    def __init__(self, reader, writer):
        self.events = EventStream(self._write, on_unshield=self._raise_if_due)
        self._reader, self._writer = reader, writer
        self._commands: queue.SimpleQueue = queue.SimpleQueue()  # for the main thread; None ends it
        self._approvals: dict[str, queue.SimpleQueue] = {}  # request_id -> where ask() waits
        self._approval_ids = itertools.count(1)
        self._lock = threading.Lock()  # guards the interrupt state against the end of a turn
        self._unfinished = 0  # user messages queued or running
        self._requested = False  # someone asked to interrupt the current turn
        self._cancelled = False  # the same, once the main thread has its signal
        self._armed = False  # the main thread is in a turn and may be interrupted
        self._eof = self._closing = self._gone = False
        self._exit_code = 0
        self._agent, self._runners = None, ()

    # -- main thread ---------------------------------------------------------------

    def run(self, agent, *runners, save=None, **info) -> int:
        """Serve until shutdown or the end of stdin. Returns the exit code.
        runners: the InterruptibleRunners that commands may be running on.
        save() runs after every turn and returns the session ID if it worked."""
        self._agent, self._runners = agent, [r for r in runners if r is not None]
        agent.check_interrupt = self.check
        handlers = {
            signal.SIGINT: signal.signal(signal.SIGINT, self._on_sigint),
            signal.SIGTERM: signal.signal(signal.SIGTERM, self._on_sigterm),
        }
        try:
            self.events.emit("ready", protocol=PROTOCOL_VERSION, model=agent.llm.model, cwd=os.getcwd(),
                             plan_mode=agent.plan_mode, mode=agent.permission.mode if agent.permission else "full",
                             messages=len(agent.messages), **info)
            threading.Thread(target=self._read_loop, name="stdin", daemon=True).start()
            while (command := self._commands.get()) is not None and not self._closing:
                if command["type"] == "undo":
                    self.events.emit("undo_finished", message=undo(), remaining=pending())
                    continue
                self._turn(command["text"])
                if save is not None and (session_id := save()):
                    self.events.emit("session_saved", session_id=session_id)
        except KeyboardInterrupt:
            self._exit_code = 130  # Ctrl+C in a terminal, with no turn to stop
        finally:
            for signum, handler in handlers.items():
                signal.signal(signum, handler)
        return self._exit_code

    def _turn(self, text: str) -> None:
        # whatever goes wrong, turn_finished has told the client
        with contextlib.suppress(KeyboardInterrupt, Exception):
            try:
                self._armed = True
                self._agent.chat(text)
            finally:
                self._armed = False
        with self._lock:  # an interrupt() halfway through completes first
            self._unfinished -= 1
            self._requested = self._cancelled = False
            for runner in self._runners:
                runner.resume()
        # normally chat() has done this; not if the interrupt hit its last lines
        self.events.end_turn("interrupted")

    def _raise_if_due(self) -> None:
        """Raise in the main thread, unless it is shielded (see EventStream), and
        once per turn: a second KeyboardInterrupt would break the clean-up."""
        if threading.current_thread() is not threading.main_thread():
            return
        if self._requested and self._armed and not self.events.shielded:
            self._armed = False
            raise KeyboardInterrupt

    def _on_sigint(self, *_) -> None:
        if self._requested:
            self._raise_if_due()  # sent by interrupt(); too late or too early is fine
        elif self._armed:  # Ctrl+C in a terminal. Not here: a handler must not wait for locks
            threading.Thread(target=self.interrupt, daemon=True).start()
        else:
            raise KeyboardInterrupt

    def _on_sigterm(self, *_) -> None:
        self._exit_code = 143
        threading.Thread(target=self.shutdown, daemon=True).start()

    # -- any thread ------------------------------------------------------------------

    def check(self) -> None:
        """Agent.check_interrupt, for the main agent and its sub-agents."""
        self._raise_if_due()
        if self._cancelled and threading.current_thread() is not threading.main_thread():
            raise KeyboardInterrupt

    def interrupt(self) -> None:
        """Stop the current turn, or the next one if it is queued but not started."""
        with self._lock:
            if not self._unfinished or self._requested:
                return
            self._requested = True
            # the signal goes first: an interrupted worker passes its
            # KeyboardInterrupt on to the main thread, which must not get two
            if hasattr(signal, "pthread_kill"):
                signal.pthread_kill(threading.main_thread().ident, signal.SIGINT)
            else:
                signal.raise_signal(signal.SIGINT)
            self._cancelled = True
            for answer in list(self._approvals.values()):
                answer.put(None)
            for runner in self._runners:
                runner.kill_running()

    def shutdown(self) -> None:
        self._closing = True
        self.interrupt()
        self._commands.put(None)

    def ask(self, name: str, arguments: dict) -> str:
        """Permission.ask: send the request, wait for the client's answer.
        Runs on the main thread, or on a worker when a sub-agent asks."""
        request_id = f"approval_{next(self._approval_ids)}"
        answer = self._approvals[request_id] = queue.SimpleQueue()
        decision = None
        try:
            permission = self._agent.permission
            self.events.emit("approval_requested", request_id=request_id, name=name, arguments=arguments,
                             preview=change_preview(name, arguments),
                             always=permission.always_rule(name, arguments),
                             outside=permission.outside(name, arguments),
                             # does bash leave a sandbox? False also if there is none to leave
                             leaves_sandbox=name == "bash" and permission.sandboxed and not permission.confined(
                                 arguments.get("outside_sandbox")))
            if self._cancelled:
                self.check()
            # registered before this look at _eof, and _read_loop sets _eof
            # before it answers everyone, so no request is left waiting
            decision = "deny" if self._eof else answer.get()
            if decision is None:
                self.check()  # raises: only interrupt() sends None
            return decision or "deny"
        finally:
            del self._approvals[request_id]
            self.events.emit("approval_resolved", request_id=request_id, decision=decision or "interrupted")

    def _write(self, event: dict) -> None:
        if self._gone:
            return
        try:
            # "replace": a lone surrogate in some tool output must not end the session
            self._writer.write(json.dumps(event, ensure_ascii=False).encode("utf-8", "replace") + b"\n")
            self._writer.flush()
        except (OSError, ValueError):
            # the client is gone, so nobody is left to work for. On a thread:
            # this one may be inside a turn, and holds the event lock
            self._gone = True
            threading.Thread(target=self.shutdown, daemon=True).start()

    # -- reader thread -----------------------------------------------------------------

    def _read_loop(self) -> None:
        try:
            for line in self._reader:
                if line.strip():
                    problem = self._handle(line)
                    if problem:
                        self.events.emit("error", message=problem)
        except (OSError, ValueError):
            pass  # the pipe broke: same as its end
        self._eof = True
        for answer in list(self._approvals.values()):
            answer.put("deny")
        self._commands.put(None)

    def _handle(self, line: bytes) -> str | None:
        """Carry out or queue one command. Returns what is wrong with it, if anything."""
        try:
            command = json.loads(line)
        except ValueError as e:
            return f"not valid JSON: {e}"
        if not isinstance(command, dict):
            return "a command must be a JSON object"
        kind = command.get("type")
        if kind == "user_message":
            text = command.get("text")
            if not isinstance(text, str) or not text.strip():
                return "user_message needs a non-empty 'text' string"
            with self._lock:
                self._unfinished += 1
            self._commands.put({"type": kind, "text": text})
        elif kind == "approval_response":
            if command.get("decision") not in DECISIONS:
                return f"approval_response needs a 'decision': {', '.join(DECISIONS)}"
            request_id = command.get("request_id")
            answer = self._approvals.get(request_id) if isinstance(request_id, str) else None
            if answer is None:
                return f"no approval is waiting under request_id {request_id!r}"
            answer.put(command["decision"])
        elif kind == "interrupt":
            self.interrupt()
        elif kind == "set_plan_mode":
            if not isinstance(command.get("enabled"), bool):
                return "set_plan_mode needs a boolean 'enabled'"
            self._agent.plan_mode = command["enabled"]
            self.events.emit("plan_mode_changed", enabled=command["enabled"])
        elif kind == "set_mode":
            if command.get("mode") not in MODES:
                return f"set_mode needs a 'mode': {', '.join(MODES)}"
            if self._agent.permission is None:
                return "this session has no permissions to set a mode for"
            self._agent.permission.mode = command["mode"]
            self.events.emit("mode_changed", mode=command["mode"])
        elif kind == "set_model":
            model = command.get("model")
            if not isinstance(model, str) or not model.strip():
                return "set_model needs a non-empty 'model' string"
            self._agent.llm.model = model.strip()
            self.events.emit("model_changed", model=model.strip())
        elif kind == "undo":
            self._commands.put({"type": kind})
        elif kind == "shutdown":
            self.shutdown()
        else:
            return f"unknown command type {kind!r}"
        return None


def change_preview(name: str, arguments: dict) -> str:
    """The diff a file change would make, for the person asked to approve it.
    Never shortened: nobody should approve lines they were not shown. Empty
    for other tools, and for a change that will fail anyway."""
    if name not in ("edit_file", "write_file"):
        return ""
    try:
        path = Path(arguments["file_path"]).expanduser().resolve()
        old = path.read_text(encoding="utf-8") if path.exists() else ""
        if name == "write_file":
            new = arguments["content"]
        else:
            target = arguments["old_string"].replace("\r\n", "\n")
            if old.count(target) != 1:
                return ""
            new = old.replace(target, arguments["new_string"].replace("\r\n", "\n"), 1)
        return unified_diff(old, new, str(path))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return ""  # the arguments are in the event as well
