"""minicoder --serve: the agent as a child process that speaks JSON lines.

One command per line on stdin, one event per line on stdout (events.py lists
the events of a turn). The web UI, tests and scripts all drive the same
engine this way; `echo '{"type": "user_message", "text": "hi"}' | minicoder
--serve` is already a complete client.

    {"type": "user_message", "text": "..."}        queued, one turn after another. Also
        "attachments": [{"id": "...", "name": "..."}], files in the directory that
        `ready` names as `uploads` (their ids are their file names, attachments.py).
        A picture with "optional": true is left out if the model cannot see
    {"type": "side_question", "text": "..."}       at once, also mid-turn: answered beside the conversation, without
        tools. Events: side_started (id, text), side_delta (id, text), side_finished (id, error or null, usage)
    {"type": "approval_response", "request_id": "...", "decision": "once|always|deny"}
    {"type": "interrupt"}                          stop the running turn
    {"type": "set_plan_mode", "enabled": true}     at once, also mid-turn
    {"type": "set_mode", "mode": "review|auto|plan|full"}   from the next tool call on.
        "plan" turns plan mode on and keeps the mode below it, any other turns it off
    {"type": "set_model", "model": "..."}          from the next model call on. Also
        "service": {"api_key", "base_url", "protocol", "auth"}, if it is another one
    {"type": "browser_response", "request_id": "...", "result": {...}}   or "error". The answer to
        the event browser_request (method, arguments), if MINICODER_HOST_BROWSER says that the client has the browser
    {"type": "set_effort", "effort": "high"}       how long the model thinks, from the next call on: low, medium, high or xhigh. Event:
        effort_changed (chosen, used, levels), see effort.py. ready and model_changed say the same as `effort`
    {"type": "stop_task", "id": "bg_1"}            a command in the background
    {"type": "compact"}                            replace all but the end of the conversation by a summary, after the
        turns queued before it. interrupt stops it. Events: compact_started, compact_finished
    {"type": "undo"}                               after the turns queued before it
    {"type": "undo_turn", "preview": true}         the same for all that the last turn has changed. preview: only say what that is
    {"type": "rewind", "turns": 2, "text": "...", "files": true, "preview": false}   forget the last two messages of the
        user and all that followed. text: the first of them, files: take back what was changed as well.
        Events: rewind_planned (turns, files with the lines that change, kept, commands, known), rewound (turns, files, kept)
    {"type": "shutdown"}                           interrupt, then exit

The end of stdin means "no more commands": queued turns still run, approvals
are denied since nobody can answer them any more, then the process exits.
With --stop-at-eof it means that the client is gone, the same as shutdown.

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
import time
from pathlib import Path

from . import attachments
from .browser.chrome import BrowserError
from .checkpoints import pending, undo
from .effort import LEVELS
from .events import EventStream
from .permissions import MODES
from .tools.edit import unified_diff

PROTOCOL_VERSION = 1
DECISIONS = ("once", "always", "deny")
BROWSER_TIMEOUT = 90  # seconds. The browser itself gives up before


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


def _wait(source: queue.SimpleQueue):
    """source.get(), but a signal always gets through. Python runs handlers on
    the main thread between two steps, so a signal that arrives just before a
    wait begins would be held up until the wait ends, perhaps forever."""
    while True:
        with contextlib.suppress(queue.Empty):
            return source.get(timeout=0.5)


class Server:
    """One agent, one client. Build it first: the agent needs its `events`
    and, for consent, its `ask`. Then hand the agent to run()."""

    def __init__(self, reader, writer, stop_at_eof: bool = False):
        self.events = EventStream(self._write, on_unshield=self._raise_if_due)
        self._reader, self._writer = reader, writer
        self._stop_at_eof = stop_at_eof
        self._commands: queue.SimpleQueue = queue.SimpleQueue()  # for the main thread; None ends it
        self._approvals: dict[str, queue.SimpleQueue] = {}  # request_id -> where ask() waits
        self._approval_ids = itertools.count(1)
        self._browsing: dict[str, queue.SimpleQueue] = {}  # request_id -> where browse() waits
        self._side_ids = itertools.count(1)
        self._lock = threading.Lock()  # guards the interrupt state against the end of a turn
        self._unfinished = 0  # user messages and compactions, queued or running
        self._requested = False  # someone asked to interrupt the current turn
        self._cancelled = False  # the same, once the main thread has its signal
        self._armed = False  # the main thread is in a turn and may be interrupted
        self._eof = self._closing = self._gone = False
        self._exit_code = 0
        self._agent, self._runners = None, ()
        self._uploads: Path | None = None

    # -- main thread ---------------------------------------------------------------

    def run(self, agent, *runners, save=None, uploads: Path | None = None, **info) -> int:
        """Serve until shutdown or the end of stdin. Returns the exit code.
        runners: the InterruptibleRunners that commands may be running on.
        save() runs after every turn and returns the session ID if it worked.
        uploads: the directory of files that messages may bring along."""
        self._uploads = uploads
        self._agent, self._runners = agent, [r for r in runners if r is not None]
        agent.check_interrupt = self.check
        if agent.background is not None:
            agent.background.on_change = lambda tasks: self.events.emit("tasks_changed", tasks=tasks)
        if agent.permission is not None and agent.permission.reviewer is not None:
            agent.permission.reviewer.check_interrupt = self.check
            agent.permission.on_review = self._reviewed
        handlers = {
            signal.SIGINT: signal.signal(signal.SIGINT, self._on_sigint),
            signal.SIGTERM: signal.signal(signal.SIGTERM, self._on_sigterm),
        }
        try:
            self.events.emit("ready", protocol=PROTOCOL_VERSION, model=agent.llm.model, cwd=os.getcwd(),
                             plan_mode=agent.plan_mode, mode=agent.permission.mode if agent.permission else "full",
                             messages=len(agent.messages), uploads=str(uploads) if uploads else None, effort=self._effort(), **info)
            threading.Thread(target=self._read_loop, name="stdin", daemon=True).start()
            while (command := _wait(self._commands)) is not None and not self._closing:
                if command["type"] == "undo":
                    self.events.emit("undo_finished", message=undo(), remaining=pending())
                    continue
                if command["type"] == "undo_turn":
                    self._undo_turn(command["preview"])
                    if save is not None:
                        save()
                    continue
                if command["type"] == "rewind":
                    if self._rewind(command) and save is not None:
                        self._saved(save)
                    continue
                if command["type"] == "compact":
                    self._compact()
                    if save is not None:
                        self._saved(save)
                    continue
                before = self._effort()
                self._turn(command["text"], command["attachments"])
                if self._effort() != before:  # the service has said what it can do
                    self.events.emit("effort_changed", effort=self._effort())
                if save is not None:
                    self._saved(save)
        except KeyboardInterrupt:
            self._exit_code = 130  # Ctrl+C in a terminal, with no turn to stop
        finally:
            for signum, handler in handlers.items():
                signal.signal(signum, handler)
        return self._exit_code

    def _effort(self) -> dict | None:
        state = getattr(self._agent.llm, "effort_state", None)
        return state() if state is not None else None

    def _saved(self, save) -> None:
        if session_id := save():
            background = self._agent.background
            self.events.emit("session_saved", session_id=session_id, tasks=len(background.running()) if background is not None else 0)

    def _rewind(self, command: dict) -> bool:
        """True: the conversation is another one now."""
        count, preview = command["turns"], command["preview"]
        try:
            done = self._agent.rewind(count, command["text"], command["files"], preview)
        except (OSError, ValueError) as e:
            self.events.emit("error", message=f"rewind failed: {e}")
            return False
        self.events.emit("rewind_planned" if preview else "rewound", turns=count, **done)
        if not preview:
            self.events.emit("usage", **self._agent._usage())
        return not preview

    def _undo_turn(self, preview: bool) -> None:
        turns = self._agent.turns
        try:
            found = {"files": [], "kept": [], "commands": False} if turns is None else (turns.describe() or {"files": [], "kept": [], "commands": False})
            done = found if preview else {**found, **self._agent.undo_turn()}
        except (OSError, ValueError) as e:
            self.events.emit("error", message=f"undo failed: {e}")
            return
        self.events.emit("turn_undo_planned" if preview else "turn_undone", **done)

    def _turn(self, text: str, files: list[dict]) -> None:
        pictures = attachments.images({"attachments": files})
        problem = "interrupted" if pictures else None
        if problem:
            with contextlib.suppress(KeyboardInterrupt):
                problem = self._blind()
        if problem and problem != "interrupted" and all(a.get("optional") for a in pictures):
            files, problem = [a for a in files if a not in pictures], None
        if problem:
            # not a turn: the message stays out of the conversation
            self.events.emit("message_refused", text=text, attachments=attachments.public(files), reason=problem,
                             model=self._agent.llm.model)
        else:
            # whatever goes wrong, turn_finished has told the client
            with contextlib.suppress(KeyboardInterrupt, Exception):
                try:
                    self._armed = True
                    self._agent.chat(text, attachments=files)
                finally:
                    self._armed = False
        self._settle()
        # normally chat() has done this; not if the interrupt hit its last lines
        self.events.end_turn("interrupted")

    def _compact(self) -> None:
        with contextlib.suppress(KeyboardInterrupt, Exception):  # compact_finished has told the client
            try:
                self._armed = True
                self._agent.compress(force=True)
            finally:
                self._armed = False
        self._settle()
        self.events.emit("usage", **self._agent._usage())

    def _settle(self) -> None:
        """What could be interrupted is over."""
        with self._lock:  # an interrupt() halfway through completes first
            self._unfinished -= 1
            self._requested = self._cancelled = False
            for runner in self._runners:
                runner.resume()

    def _blind(self) -> str | None:
        """Why the model cannot be shown a picture, if it cannot. Asking it
        takes a few seconds the first time, so this can be interrupted."""
        try:
            self._armed = True
            return None if self._agent.llm.can_see() else "blind"
        except Exception as e:  # noqa: BLE001 -- no connection, no budget: the client has to hear it
            return str(e) or type(e).__name__
        finally:
            self._armed = False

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
                             preview=change_preview(name, arguments) or skill_preview(permission.about(name, arguments).get("skill")),
                             always=permission.always_rule(name, arguments),
                             outside=permission.outside(name, arguments),
                             # does bash leave a sandbox? False also if there is none to leave
                             leaves_sandbox=permission.confined() and (name == "preview_server" or (
                                 name == "bash" and not permission.confined(arguments.get("outside_sandbox")))),
                             # auto mode gives up after several refusals: why the last one was refused
                             blocked=permission.blocked, **permission.about(name, arguments))
            if self._cancelled:
                self.check()
            # registered before this look at _eof, and _read_loop sets _eof
            # before it answers everyone, so no request is left waiting
            decision = "deny" if self._eof else _wait(answer)
            if decision is None:
                self.check()  # raises: only interrupt() sends None
            return decision or "deny"
        finally:
            del self._approvals[request_id]
            self.events.emit("approval_resolved", request_id=request_id, decision=decision or "interrupted")

    def browse(self, method: str, arguments: dict) -> dict:
        """Let the client do something in its browser."""
        request_id = f"browser_{next(self._approval_ids)}"
        answer = self._browsing[request_id] = queue.SimpleQueue()
        try:
            self.events.emit("browser_request", request_id=request_id, method=method, arguments=arguments)
            end = time.monotonic() + BROWSER_TIMEOUT
            while time.monotonic() < end and not self._eof:
                self.check()
                with contextlib.suppress(queue.Empty):
                    reply = answer.get(timeout=0.2)
                    if "error" in reply:
                        raise BrowserError(str(reply["error"]))
                    return reply["result"]
            raise BrowserError("the browser does not answer")
        finally:
            del self._browsing[request_id]

    def _answer_aside(self, text: str) -> None:
        """On a thread of its own, so a running turn goes on meanwhile."""
        id, error, usage = f"side_{next(self._side_ids)}", None, None
        self.events.emit("side_started", id=id, text=text)
        try:
            self._agent.side_question(text, lambda said: self.events.emit("side_delta", id=id, text=said))
            usage = self._agent._usage()
        except Exception as e:  # noqa: BLE001 -- whatever it is, the client waits for an end
            error = str(e) or type(e).__name__
        self.events.emit("side_finished", id=id, error=error, usage=usage)

    def _reviewed(self, name: str, arguments: dict, verdict) -> None:
        """Permission.on_review. One at a time: it holds a lock meanwhile."""
        if verdict is None:
            self.events.emit("review_started", name=name, arguments=arguments)
        else:
            self.events.emit("review_finished", name=name, arguments=arguments, decision=verdict.decision, reason=verdict.reason)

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
        if self._stop_at_eof:
            self.shutdown()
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
            text = command.get("text", "")
            try:
                files = attachments.resolve(command.get("attachments", []), self._uploads)
            except ValueError as e:
                return str(e)
            if not isinstance(text, str) or not (text.strip() or files):
                return "user_message needs a non-empty 'text' string"
            with self._lock:
                self._unfinished += 1
            self._commands.put({"type": kind, "text": text, "attachments": files})
        elif kind == "side_question":
            text = command.get("text")
            if not isinstance(text, str) or not text.strip():
                return "side_question needs a non-empty 'text' string"
            threading.Thread(target=self._answer_aside, args=(text,), daemon=True).start()
        elif kind == "approval_response":
            if command.get("decision") not in DECISIONS:
                return f"approval_response needs a 'decision': {', '.join(DECISIONS)}"
            request_id = command.get("request_id")
            answer = self._approvals.get(request_id) if isinstance(request_id, str) else None
            if answer is None:
                return f"no approval is waiting under request_id {request_id!r}"
            answer.put(command["decision"])
        elif kind == "browser_response":
            waiting = self._browsing.get(str(command.get("request_id")))
            if waiting is not None:  # or the turn was interrupted meanwhile
                waiting.put(command if "error" in command or isinstance(command.get("result"), dict) else {"error": "no result"})
        elif kind == "interrupt":
            self.interrupt()
        elif kind == "set_plan_mode":
            if not isinstance(command.get("enabled"), bool):
                return "set_plan_mode needs a boolean 'enabled'"
            self._agent.plan_mode = command["enabled"]
            self.events.emit("plan_mode_changed", enabled=command["enabled"])
        elif kind == "set_mode":
            mode = command.get("mode")
            if mode not in (*MODES, "plan"):
                return f"set_mode needs a 'mode': {', '.join((*MODES, 'plan'))}"
            if self._agent.permission is None:
                return "this session has no permissions to set a mode for"
            if mode != "plan":
                self._agent.permission.mode = mode
                self.events.emit("mode_changed", mode=mode)
            if self._agent.plan_mode != (mode == "plan"):
                self._agent.plan_mode = mode == "plan"
                self.events.emit("plan_mode_changed", enabled=mode == "plan")
        elif kind == "set_model":
            model = command.get("model")
            if not isinstance(model, str) or not model.strip():
                return "set_model needs a non-empty 'model' string"
            service = command.get("service")
            if service is not None:
                if not isinstance(service, dict) or not hasattr(self._agent.llm, "connect"):
                    return "set_model: this 'service' cannot be used"
                try:
                    self._agent.llm.connect(**service)
                except (TypeError, ValueError) as e:
                    return f"set_model: {type(e).__name__}"  # not its text, which may contain the key
            self._agent.llm.model = model.strip()
            self.events.emit("model_changed", model=model.strip(), effort=self._effort())
        elif kind == "set_effort":
            if command.get("effort") not in LEVELS:
                return f"set_effort needs an 'effort': {', '.join(LEVELS)}"
            self._agent.llm.effort = command["effort"]
            self.events.emit("effort_changed", effort=self._effort())
        elif kind == "stop_task":
            if self._agent.background is None or not self._agent.background.stop(str(command.get("id"))):
                return "this command does not run any more"
        elif kind == "undo_turn":
            self._commands.put({"type": kind, "preview": command.get("preview") is True})
        elif kind == "rewind":
            if type(command.get("turns")) is not int or not isinstance(command.get("text"), str):
                return "rewind needs a number 'turns' and a string 'text'"
            self._commands.put({"type": kind, "turns": command["turns"], "text": command["text"],
                                "files": command.get("files") is not False, "preview": command.get("preview") is True})
        elif kind == "compact":
            with self._lock:
                self._unfinished += 1
            self._commands.put({"type": kind})
        elif kind == "undo":
            self._commands.put({"type": kind})
        elif kind == "shutdown":
            self.shutdown()
        else:
            return f"unknown command type {kind!r}"
        return None


def skill_preview(path: str | None) -> str:
    """The instructions that the user is asked to agree to, see trust.py."""
    try:
        return unified_diff("", Path(path).read_text(encoding="utf-8"), path) if path else ""
    except (OSError, ValueError):
        return ""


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
