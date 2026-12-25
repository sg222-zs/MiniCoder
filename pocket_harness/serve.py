"""The engine of one conversation as a child process that speaks JSON lines.

One command per line on stdin, one event per line on stdout (events.py lists
the events of a turn). The desktop's Host, the tests and the evaluations all
drive it this way, see start.py for how it is started.

    {"type": "user_message", "text": "...", "id": "m1"}   queued. Also
        "attachments": [{"id": "...", "name": "..."}], files in the directory that
        `ready` names as `uploads` (their ids are their file names, attachments.py).
        A picture with "optional": true is left out if the model cannot see.
        id: the client's name for it, or one is made up. Where it ends up:
        - nothing runs: it begins a turn, turn_started has it as message_id
        - a turn runs: it joins that turn after the tools that run now, before the next
          call of the model (event message_added: id, text, attachments). If the model
          is only writing its answer, it begins the next turn instead
        - it cannot go along (a picture for a model that does not see): message_refused
          (id, text, attachments, reason, model)
        follow_up=true keeps the message for a new turn. task={timeout_s, max_tokens,
        acceptance, check_command, unattended} starts a managed turn. resume_task selects a paused task by ID.
        Explicit task commands always wait for their own turn. Commands queued
        before them (compact, undo, rewind) are carried out first.
    {"type": "check_version", "id": "..."} recheck the verified workspace without a model request
    {"type": "finish_task", "id": "..."} mark the latest task ended, without executing a model request
    {"type": "withdraw_message", "id": "m1"}       take it back while it waits. Event: message_withdrawn (id,
        text, attachments). Nothing, if it is on its way already: one of the events above follows
    {"type": "send_now"}                           stop the running turn, so that the messages that wait begin the next
    {"type": "side_question", "text": "..."}       at once, also mid-turn: answered beside the conversation, without
        tools. Events: side_started (id, text), side_delta (id, text), side_finished (id, error or null, usage)
    {"type": "approval_response", "request_id": "...", "decision": "once|always|deny"}
    {"type": "allow_once", "name": "bash", "arguments": {...}}   a call that the review has blocked may run after all, this very one and
        one time. The client then sends a message of the user that says so, or the model would not try it again
    {"type": "interrupt"}                          stop the running turn
    {"type": "set_plan_mode", "enabled": true}     at once, also mid-turn
    {"type": "set_mode", "mode": "review|auto|plan|full"}   from the next tool call on.
        "plan" turns plan mode on and keeps the mode below it, any other turns it off
    {"type": "set_model", "model": "..."}          from the next model call on. Also
        "service": {"api_key", "base_url", "protocol", "auth"}, if it is another one
    {"type": "browser_response", "request_id": "...", "result": {...}}   or "error". The answer to
        the event browser_request (method, arguments), if MINICODER_HOST_BROWSER says that the client has the browser
    {"type": "set_executor", "model": "…"}        a second model that carries out what the main one plans (orchestrator.py), null: none.
                                                  With "effort" and "service" if they are not those of the conversation. Event: executor_changed
    {"type": "board_post", "text": "@api …"}      to the members of the swarm that runs, see swarm.py
    {"type": "set_effort", "effort": "high"}       how long the model thinks, from the next call on: off, low, medium, high or xhigh. Event:
        effort_changed (chosen, used, levels), see effort.py. ready and model_changed say the same as `effort`
    {"type": "remember", "text": "..."}            keep this in the memory, at once and beside a turn that runs (/remember).
        Event: memory_saved (name, kind, store, file, description, body), which also follows when a turn has
        found something worth keeping. Or error, if memory is off or the note cannot be kept
    {"type": "mcp_reconnect", "name": "fs"}       start that MCP server again. Event: mcp_changed (servers), as `mcp` in ready
    {"type": "stop_task", "id": "bg_1"}            a command in the background
    {"type": "set_goal", "condition": "…"}        what /goal in a message does, but without a turn. null: no goal any more. Event: goal_changed
    {"type": "to_background", "id": "bg_2"}        the bash call stops waiting for it
    {"type": "compact"}                            replace all but the end of the conversation by a summary, after the
        turns queued before it. interrupt stops it. Events: compact_started, compact_finished
    {"type": "undo"}                               after the turns queued before it
    {"type": "undo_turn", "preview": true}         the same for all that the last turn has changed. preview: only say what that is
    {"type": "file_reverted", "path": "/abs/a.txt"}   the Host has put the file back as it was before the conversation
        (U6f): undo leaves it alone from now on, and the model is told. Event: file_reverted (path)
    {"type": "rewind", "turns": 2, "text": "...", "files": true, "preview": false}   forget the last two messages of the
        user and all that followed. text: the first of them, files: take back what was changed as well.
        Events: rewind_planned (turns, files with the lines that change, kept, commands, known), rewound (turns, files, kept)
    {"type": "shutdown"}                           interrupt, then exit

The end of stdin means "no more commands": queued turns still run, approvals
are denied since nobody can answer them any more, then the process exits.
With --stop-at-eof it means that the client is gone, the same as shutdown.

`ready` has `unfinished` when the last turn of a resumed conversation did not end (U6c):
{"reason": "crashed" | "closed", "calls": the calls that did not finish}, else null. The
client offers to go on; the next message, whatever it says, brings the model a note of it.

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
import uuid
from collections import deque
from pathlib import Path

from . import attachments, constraints
from .browser.chrome import BrowserError
from .browser.manager import HAND_OVER
from .checkpoints import pending, undo
from .effort import LEVELS
from .events import EventStream
from .llm import purpose
from .permissions import MODES
from .runs import Run, summary
from .tools.ask_user import safe_answers
from .tools.edit import unified_diff
from .verification import Verification, invalidate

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
        # for the main thread, in the order they came; None ends it. A list, not a queue: a
        # message that waits may be taken back, or join the running turn (see _take)
        self._commands: deque = deque()
        self._arrived = threading.Condition()  # guards _commands
        self._task_ids = deque(maxlen=128)
        self._approvals: dict[str, queue.SimpleQueue] = {}  # request_id -> where ask() waits
        self._approval_ids = itertools.count(1)
        self._questions: dict[str, dict] = {}  # request_id -> {"queue": SimpleQueue, "held": bool}
        self._question_ids = itertools.count(1)
        self._browsing: dict[str, queue.SimpleQueue] = {}  # request_id -> where browse() waits
        self._side_ids = itertools.count(1)
        self._lock = threading.Lock()  # guards the interrupt state against the end of a turn
        self._unfinished = 0  # user messages and compactions, queued or running
        self._requested = False  # someone asked to interrupt the current turn
        self._cancelled = False  # the same, once the main thread has its signal
        self._armed = False  # the main thread is in a turn and may be interrupted
        self._active = False  # a turn or a compaction runs, see send_now
        self._eof = self._closing = self._gone = False
        self._exit_code = 0
        self._agent, self._runners = None, ()
        self._uploads: Path | None = None

    # -- main thread ---------------------------------------------------------------

    def run(self, agent, *runners, save=None, uploads: Path | None = None, **info) -> int:
        """Serve until shutdown or the end of stdin. Returns the exit code.
        runners: the InterruptibleRunners that commands may be running on.
        save() runs after every turn and returns the session ID if it worked. save(unfinished="closed"):
        the turn was stopped because the program is closing, so it can be continued when it opens again.
        uploads: the directory of files that messages may bring along."""
        self._uploads = uploads
        self._agent, self._runners = agent, [r for r in runners if r is not None]
        agent.check_interrupt = self.check
        agent.incoming = self._take
        agent.called = self._called
        agent.later = lambda job: threading.Thread(target=job, daemon=True).start()
        if agent.background is not None:
            agent.background.on_change = self._tasks_changed
            agent.background.on_said = lambda lines: self.events.emit("tasks_said", lines=lines)
        if pins := constraints.current(agent.messages):
            info["pins"] = list(pins.values())
        if agent.task:
            if agent.task["status"] == "running" and not agent.resumed:
                agent.task["status"] = "attention"
            if invalidate(agent.task) and save and not agent.resumed:
                save()
            self._task_ids.extend(agent.task.get("request_ids", ()))
            info["task"] = summary(agent.task)
            if agent.resumed:
                info["task"]["status"] = "attention"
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
                             messages=len(agent.messages), uploads=str(uploads) if uploads else None, effort=self._effort(),
                             goal=agent.goal.state() if agent.goal is not None else None, **info)
            if getattr(agent, "start_mcp", None):
                agent.start_mcp()
            threading.Thread(target=self._read_loop, name="stdin", daemon=True).start()
            while (command := self._next()) is not None and not self._closing:
                if command["type"] in ("finish_task", "check_version"):
                    if agent.task and agent.task["id"] == command["id"] and not agent.resumed:
                        stale = invalidate(agent.task)
                        close = command["type"] == "finish_task" and not stale
                        if close:
                            agent.task["status"] = "ended"
                        self.events.emit("task_closed" if close else "task_updated", task=summary(agent.task))
                        if save and (stale or close):
                            self._saved(save)
                    continue
                if command["type"] in ("undo", "undo_turn", "rewind"):
                    self._restore(command, save)
                    continue
                if command["type"] == "file_reverted":
                    self._agent.file_reverted(command["path"])
                    self.events.emit("file_reverted", path=command["path"])
                    if invalidate(agent.task):
                        self.events.emit("task_updated", task=summary(agent.task))
                    if save is not None:
                        save()
                    continue
                if command["type"] == "save":
                    if save is not None:
                        self._saved(save)
                    continue
                if command["type"] == "compact":
                    self._compact()
                    if save is not None:
                        self._saved(save)
                    continue
                before = self._effort()
                closed = self._turn(command)
                if self._effort() != before:  # the service has said what it can do
                    self.events.emit("effort_changed", effort=self._effort())
                if save is not None:
                    self._saved(save, **({"unfinished": "closed"} if closed else {}))
        except KeyboardInterrupt:
            self._exit_code = 130  # Ctrl+C in a terminal, with no turn to stop
        finally:
            for signum, handler in handlers.items():
                signal.signal(signum, handler)
        return self._exit_code

    def _effort(self) -> dict | None:
        state = getattr(self._agent.llm, "effort_state", None)
        return state() if state is not None else None

    def _saved(self, save, **how) -> None:
        if session_id := save(**how):
            background = self._agent.background
            self.events.emit("session_saved", session_id=session_id, tasks=len(background.running()) if background is not None else 0)

    def _restore(self, command, save):
        agent = self._agent
        writer = agent.writer if not command.get("preview") or command["type"] == "undo" else None
        if writer and ((agent.background and agent.background.running()) or not writer.acquire()):
            self.events.emit("error", message="Workspace busy. Wait for running commands and writers to finish.")
            return
        try:
            if command["type"] == "undo":
                self.events.emit("undo_finished", message=undo(), remaining=pending())
            elif command["type"] == "undo_turn":
                self._undo_turn(command["preview"])
            elif self._rewind(command) and save:
                self._saved(save)
            if not command.get("preview") and invalidate(agent.task):
                self.events.emit("task_updated", task=summary(agent.task))
                if save:
                    save()
            elif command["type"] == "undo_turn" and save:
                save()
        finally:
            if writer:
                writer.release()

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

    def _next(self) -> dict | None:
        """The next command for the main thread. Waits in short steps, see _wait."""
        with self._arrived:
            while not self._commands:
                self._arrived.wait(0.5)
            command = self._commands.popleft()
        if command is not None and command["type"] in ("user_message", "compact"):
            with self._lock:
                self._active = True
        return command

    def _put(self, command: dict | None) -> None:
        with self._arrived:
            self._commands.append(command)
            self._arrived.notify()

    def _tasks_changed(self, tasks):
        self.events.emit("tasks_changed", tasks=tasks)
        with self._lock:
            if not self._active:
                self._release_writer()

    def _release_writer(self):
        agent = self._agent
        if agent.writer and not (agent.background and agent.background.running()):
            agent.writer.release()

    def _prepare_run(self, command):
        agent = self._agent
        prior = agent.task if agent.resumed and "task" not in command else None
        if "resume_task" in command:
            if (not agent.task or agent.task["id"] != command["resume_task"] or agent.task["status"] != "attention"
                    or "task" in command):
                raise ValueError("This task cannot be resumed")
            prior = agent.task
        if prior and prior.get("status") == "ended":
            prior = None
        if "task" not in command and not prior:
            return None
        if agent.background and agent.background.running():
            raise ValueError("Finish background commands before starting a managed task")
        request_id = command.get("request_id")
        if request_id and request_id in self._task_ids:
            raise ValueError("Duplicate task request. No action was repeated.")
        run = Run(command.get("task"), command["text"], agent._models(), prior)
        if run.unattended and (not agent.permission or agent.permission.allow_all):
            raise ValueError("Unattended tasks cannot use full permissions")
        if run.settings["acceptance"] or run.settings.get("check_command"):
            goal = agent.new_goal(run.settings["acceptance"] or "The required check must succeed and the task must be complete.")
            run.verification = Verification(run, goal)
        return run

    def _turn(self, command: dict) -> bool:
        """True: it was stopped because the program is closing, not because the user wanted it."""
        def blind():
            with contextlib.suppress(KeyboardInterrupt):
                return self._blind()
            return "interrupted"

        agent, timer, stopped = self._agent, None, False
        try:
            if action := constraints.change(command["text"], command["id"]):
                constraints.apply(agent.messages, {}, action)  # validate before changing the active task
            run = self._prepare_run(command)
        except (TypeError, ValueError, KeyError) as exc:
            self.events.emit("message_refused", id=command["id"], text=command["text"], attachments=attachments.public(command["attachments"]),
                             reason=str(exc), model=agent.llm.model)
            self._settle()
            return bool(agent.resumed)
        files = self._admit(command, blind)
        if files is not None:
            if run:
                if command.get("request_id"):
                    self._task_ids.append(command["request_id"])
                run.data["request_ids"] = list(self._task_ids)
            agent.run = run
            agent.task = run.data if run else None
            if run:
                if agent.permission:
                    agent.permission.unattended = "strict" if run.unknown else run.unattended
                for model in run.models:
                    model.task_budget = run
                seconds = max(0, run.settings["timeout_s"] - run.elapsed)
                timer = threading.Timer(seconds, self.interrupt, args=(run,))
                timer.daemon = True
                timer.start()
            try:
                self._armed = True
                agent.chat(command["text"], attachments=files, message_id=command["id"])
            except KeyboardInterrupt:
                stopped = True
            except Exception:  # noqa: BLE001, S110 -- chat already emitted the error
                pass
            finally:
                self._armed = False
                if timer:
                    timer.cancel()
                    timer.join()
                if run:
                    if agent.background and agent.background.running():
                        agent.background.cancel_all()
                    for model in run.models:
                        model.task_budget = None
                    if agent.permission:
                        agent.permission.unattended = False
                    agent.run = None
        self._settle()
        with self._lock:
            self._release_writer()
        # normally chat() has done this; not if the interrupt hit its last lines
        self.events.end_turn("interrupted")
        return (stopped and self._closing) or (files is None and bool(agent.resumed))

    def _compact(self) -> None:
        with contextlib.suppress(KeyboardInterrupt, Exception):  # compact_finished has told the client
            try:
                self._armed = True
                self._agent.compress(force=True)
            finally:
                self._armed = False
        self._settle()
        self.events.emit("usage", **self._agent._usage())

    def _admit(self, command: dict, sight) -> list[dict] | None:
        """The attachments that go along with the message, or None if it cannot: then the
        client hears why, and it stays out of the conversation. sight() says why the model
        cannot see pictures, if it cannot."""
        files = command["attachments"]
        pictures = attachments.images({"attachments": files})
        problem = sight() if pictures else None
        if problem and problem != "interrupted" and all(a.get("optional") for a in pictures):
            files, problem = [a for a in files if a not in pictures], None
        if problem:
            self.events.emit("message_refused", id=command["id"], text=command["text"], attachments=attachments.public(files),
                             reason=problem, model=self._agent.llm.model)
            return None
        return files

    def _take(self) -> list[dict]:
        """Agent.incoming: the messages that wait at the front of the queue join the running turn.
        Not those behind a compaction or an undo, which come first; none once the turn is to stop.
        The agent calls this shielded from interrupts (EventStream.uninterrupted), so that a
        message, once taken, is never lost."""
        with self._lock:
            if self._requested or self._closing:
                return []
        with self._arrived:
            taken = []
            # A follow-up waits for a new turn. A later correction can still
            # reach this turn, but never jump a pending rewind or compaction.
            for cmd in self._commands:
                if cmd is None or cmd["type"] != "user_message":
                    break
                if not cmd.get("follow_up"):
                    taken.append(cmd)
            for cmd in taken:
                self._commands.remove(cmd)
        if not taken:
            return []
        with self._lock:
            self._unfinished -= len(taken)  # they are part of the turn that runs, which counts already
        found = []
        for command in taken:
            files = self._admit(command, self._sight)
            if files is not None:
                found.append({**command, "attachments": files})
        return found

    def _called(self) -> str | None:
        """Agent.called: what of the queue would wake a turn that rests. Not its end: the turn still finishes its work."""
        with self._arrived:
            for cmd in self._commands:
                if cmd is None:
                    return None
                if cmd["type"] != "user_message":
                    return "other"
                if not cmd.get("follow_up"):
                    return "message"
            return "other" if self._commands else None

    def _withdraw(self, id) -> None:
        with self._arrived:
            found = next((c for c in self._commands if c is not None and c["type"] == "user_message" and c["id"] == id), None)
            if found is not None:
                self._commands.remove(found)
        if found is None:
            return  # too late: turn_started, message_added or message_refused tells where it went
        with self._lock:
            self._unfinished -= 1
        self.events.emit("message_withdrawn", id=id, text=found["text"], attachments=attachments.public(found["attachments"]))

    def _send_now(self) -> None:
        with self._arrived:
            waiting = any(c is not None and c["type"] == "user_message" for c in self._commands)
        with self._lock:
            active = self._active
        if waiting and active:  # not when nothing runs: interrupt() would stop the message that is about to begin
            self.interrupt()

    def _settle(self) -> None:
        """What could be interrupted is over."""
        with self._lock:  # an interrupt() halfway through completes first
            self._unfinished -= 1
            self._active = False
            self._requested = self._cancelled = False
            for runner in self._runners:
                runner.resume()
            if self._agent is not None:
                for llm in self._agent._models():
                    reset = getattr(llm, "reset_cancel", None)
                    if reset is not None:
                        reset()

    def _blind(self) -> str | None:
        """Why the model cannot be shown a picture, if it cannot. Asking it
        takes a few seconds the first time, so this can be interrupted."""
        try:
            self._armed = True
            return self._sight()
        finally:
            self._armed = False

    def _sight(self) -> str | None:
        try:
            return None if self._agent.llm.can_see() else "blind"
        except Exception as e:  # noqa: BLE001 -- no connection, no budget: the client has to hear it
            return str(e) or type(e).__name__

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

    def interrupt(self, expired=None) -> None:
        """Stop the current turn, or the next one if it is queued but not started."""
        kills = []
        with self._lock:
            if expired is not None:
                if self._agent.run is not expired or not self._active:
                    return
                expired.expired = True
            if not self._unfinished:
                return
            first = not self._requested
            self._requested = True
            if first or self._armed:
                # the signal goes first: an interrupted worker passes its
                # KeyboardInterrupt on to the main thread, which must not get two
                if hasattr(signal, "pthread_kill"):
                    signal.pthread_kill(threading.main_thread().ident, signal.SIGINT)
                else:
                    signal.raise_signal(signal.SIGINT)
            self._cancelled = True
            approvals = list(self._approvals.values())
            questions = [entry["queue"] for entry in self._questions.values()]
            browsing = list(self._browsing.values())
            models = self._agent._models() if self._agent is not None else []
            background = getattr(self._agent, "background", None)
            for runner in self._runners:
                kills.extend(runner.stop() if hasattr(runner, "stop") else [runner.kill_running])
        for answer in approvals:
            answer.put(None)
        for q in questions:
            q.put(None)
        for b in browsing:
            b.put(None)
        for llm in models:
            abort = getattr(llm, "abort", None)
            if abort is not None:
                abort()
        if background is not None:
            with background._changed:
                background._changed.notify_all()
        for kill in kills:
            kill()

    def shutdown(self) -> None:
        self._closing = True
        self.interrupt()
        self._put(None)

    def _reconnect_mcp(self, name: str) -> None:
        """On a thread of its own: a handshake may take seconds, and the turn goes on meanwhile."""
        from . import mcp

        try:
            servers = mcp.reconnect(name)
        except ValueError as e:
            self.events.emit("error", message=str(e))
            return
        self.events.emit("mcp_changed", servers=servers)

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

    def ask_user(self, questions: list[dict], timeout_s: int = 0) -> dict:
        """AskUserTool callback: emit question_requested and wait for response or safe timeout."""
        request_id = f"question_{next(self._question_ids)}"
        entry = {"queue": queue.SimpleQueue(), "held": False}
        self._questions[request_id] = entry
        status, answers = "interrupted", safe_answers(questions)
        try:
            self.events.emit("question_requested", request_id=request_id, questions=questions, timeout_s=timeout_s)
            elapsed, last = 0.0, time.monotonic()
            while True:
                self.check()
                now = time.monotonic()
                if not entry["held"]:
                    elapsed += now - last
                last = now
                if self._eof or 0 < timeout_s <= elapsed:
                    status = "dismissed" if self._eof else "timed_out"
                    break
                wait = 0.2 if timeout_s <= 0 or entry["held"] else min(0.2, max(0.01, timeout_s - elapsed))
                with contextlib.suppress(queue.Empty):
                    reply = entry["queue"].get(timeout=wait)
                    if reply is None:
                        self.check()
                    elif reply.get("action") == "dismiss":
                        status = "dismissed"
                    else:
                        status = "answered"
                        if isinstance(reply.get("answers"), dict):
                            answers = reply["answers"]
                    break
            return {"status": status, "answers": answers}
        finally:
            self._questions.pop(request_id, None)
            self.events.emit("question_resolved", request_id=request_id, status=status, answers=answers)

    def history_search(self, query, limit):
        return self.browse("history_search", {"query": query, "limit": limit}, kind="history")["rows"]

    def browse(self, method: str, arguments: dict, kind: str = "browser"):
        """Let the client do something: in its browser, or kind: search, history, or harness, see tools/harness.py."""
        request_id = f"browser_{next(self._approval_ids)}"
        answer = self._browsing[request_id] = queue.SimpleQueue()
        try:
            self.events.emit(f"{kind}_request", request_id=request_id, method=method, arguments=arguments)
            # the user may take a while to log in
            end = time.monotonic() + (HAND_OVER + 60 if arguments.get("action") == "handoff" else BROWSER_TIMEOUT)
            while time.monotonic() < end and not self._eof:
                self.check()
                with contextlib.suppress(queue.Empty):
                    reply = answer.get(timeout=0.2)
                    if reply is None:
                        self.check()
                        raise BrowserError("interrupted")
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

    def _remember(self, text: str) -> None:
        try:
            with purpose("memory"):
                kept = self._agent.memory.remember(text, self._agent.llm)  # memory_saved tells the client
        except Exception as e:  # noqa: BLE001 -- a disk error, say
            kept, text = None, f"{text}: {e}"
        if kept is None:
            self.events.emit("error", message=f"could not remember {text[:80]!r}: not kept (a secret, or that kind of memory is off)")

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
        for entry in list(self._questions.values()):
            entry["queue"].put({"action": "dismiss"})
        self._put(None)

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
            text, id = command.get("text", ""), command.get("id")
            if not isinstance(id, str) or not id:
                id = uuid.uuid4().hex
            try:
                files = attachments.resolve(command.get("attachments", []), self._uploads)
                if not isinstance(text, str) or not (text.strip() or files):
                    raise ValueError("user_message needs a non-empty 'text' string")
            except ValueError as e:
                # with its id, so that the client knows which one it gets back
                self.events.emit("message_refused", id=id, text=text if isinstance(text, str) else "", attachments=[],
                                 reason=str(e), model=self._agent.llm.model)
                return None
            with self._lock:
                self._unfinished += 1
            self._put({"type": kind, "id": id, "text": text, "attachments": files,
                       "request_id": id if command.get("id") == id else None,
                       "follow_up": command.get("follow_up") is True or "task" in command or "resume_task" in command,
                       **({"resume_task": command["resume_task"]} if "resume_task" in command else {}),
                       **({"task": command["task"]} if "task" in command else {})})
        elif self._agent.run and (self._agent.run.unattended or self._agent.run.unknown) and kind in (
                "set_mode", "set_model", "set_executor", "mcp_reconnect", "remember", "side_question", "set_plan_mode"):
            return "Stop the unattended task before changing services, permissions or starting other actions"
        elif kind in ("finish_task", "check_version"):
            self._put({"type": kind, "id": command.get("id")})
        elif kind == "withdraw_message":
            self._withdraw(command.get("id"))
        elif kind == "send_now":
            self._send_now()
        elif kind == "remember":
            text = command.get("text")
            if not isinstance(text, str) or not text.strip():
                return "remember needs a non-empty 'text' string"
            if self._agent.memory is None:
                return "memory is off for this project"
            threading.Thread(target=self._remember, args=(text,), daemon=True).start()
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
        elif kind == "allow_once":
            name, arguments = command.get("name"), command.get("arguments")
            if self._agent.permission is None or not isinstance(name, str) or not isinstance(arguments, dict):
                return "allow_once needs a 'name' and 'arguments'"
            self._agent.permission.allow_once(name, arguments)
        elif kind == "question_response":
            request_id = command.get("request_id")
            action = command.get("action")
            if action not in ("answer", "dismiss"):
                return "question_response needs an 'action': answer, dismiss"
            entry = self._questions.get(request_id) if isinstance(request_id, str) else None
            if entry is None:
                return f"no question is waiting under request_id {request_id!r}"
            entry["queue"].put({"action": action, "answers": command.get("answers")})
        elif kind == "question_hold":
            request_id = command.get("request_id")
            held = command.get("held")
            if not isinstance(held, bool):
                return "question_hold needs a boolean 'held'"
            entry = self._questions.get(request_id) if isinstance(request_id, str) else None
            if entry is not None:
                entry["held"] = held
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
                    if self._agent.judge is not None:
                        self._agent.judge.connect(**service)
                except (TypeError, ValueError) as e:
                    return f"set_model: {type(e).__name__}"  # not its text, which may contain the key
            self._agent.llm.model = model.strip()
            self.events.emit("model_changed", model=model.strip(), effort=self._effort())
        elif kind == "set_effort":
            if command.get("effort") not in LEVELS:
                return f"set_effort needs an 'effort': {', '.join(LEVELS)}"
            self._agent.llm.effort = command["effort"]
            self.events.emit("effort_changed", effort=self._effort())
        elif kind == "set_executor":
            model, effort, service = command.get("model"), command.get("effort") or "", command.get("service")
            if model is not None and (not isinstance(model, str) or not model.strip()) or effort not in ("", *LEVELS):
                return "set_executor needs a 'model', or null for none"
            old = self._agent.executor_llm
            try:
                self._agent.executor_llm = self._agent.new_executor(model.strip(), service, effort) if model else None
            except (TypeError, ValueError, AttributeError) as e:
                return f"set_executor: {type(e).__name__}"  # not its text, which may contain the key
            if old is not None:
                self._agent.side_llms.append(old)  # what it has used stays in the sum
            self.events.emit("executor_changed", model=model and model.strip())
        elif kind == "board_post":
            text, tool = command.get("text"), self._agent.agent_tool
            board = tool.board if tool is not None else None
            if not isinstance(text, str) or not text.strip():
                return "board_post needs a non-empty 'text' string"
            if board is None:
                return "这个协作已经结束了，请直接在对话里说"
            board.post("user", text)
        elif kind == "mcp_reconnect":
            threading.Thread(target=self._reconnect_mcp, args=(str(command.get("name")),), daemon=True).start()
        elif kind == "stop_task":
            if self._agent.background is None or not self._agent.background.stop(str(command.get("id"))):
                return "this command does not run any more"
        elif kind == "set_goal":
            condition = command.get("condition")
            if condition is not None and (not isinstance(condition, str) or not condition.strip()):
                return "set_goal needs a 'condition', or null for none"
            self._agent.set_goal(condition)
            with self._lock:
                active = self._active
            if not active:  # a turn saves by itself
                self._put({"type": "save"})
        elif kind == "to_background":
            if self._agent.background is None or not self._agent.background.to_background(str(command.get("id"))):
                return "this command does not run in the foreground any more"
        elif kind == "undo_turn":
            self._put({"type": kind, "preview": command.get("preview") is True})
        elif kind == "file_reverted":
            if not isinstance(command.get("path"), str) or not os.path.isabs(command["path"]):
                return "file_reverted needs an absolute 'path'"
            self._put({"type": kind, "path": command["path"]})
        elif kind == "rewind":
            if type(command.get("turns")) is not int or not isinstance(command.get("text"), str):
                return "rewind needs a number 'turns' and a string 'text'"
            self._put({"type": kind, "turns": command["turns"], "text": command["text"],
                                "files": command.get("files") is not False, "preview": command.get("preview") is True})
        elif kind == "compact":
            with self._lock:
                self._unfinished += 1
            self._put({"type": kind})
        elif kind == "undo":
            self._put({"type": kind})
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
    if name not in ("edit_file", "write_file", "delete_file"):
        return ""
    try:
        path = Path(arguments["file_path"]).expanduser().resolve()
        old = path.read_text(encoding="utf-8") if path.exists() else ""
        if name == "delete_file":
            new = ""
        elif name == "write_file":
            new = arguments["content"]
        else:
            target = arguments["old_string"].replace("\r\n", "\n")
            if old.count(target) != 1:
                return ""
            new = old.replace(target, arguments["new_string"].replace("\r\n", "\n"), 1)
        return unified_diff(old, new, str(path))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return ""  # the arguments are in the event as well
