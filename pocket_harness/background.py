"""Background bash commands: start now, hear about the result later.

Every command is a task. The bash tool waits for one in the foreground, but only
for its `timeout`: a command that takes longer goes on in the background instead of
being killed. With run_in_background=true it is there from the start. A thread waits
for the process, and the result enters the conversation as a notice before the next
model call (see docs/改造方案.md section 8.F; modelled on learn-claude-code s11).
When the model has nothing else to do, the turn rests until then, see rest.py.
MINICODER_BACKGROUND=0 turns this off: then a command is killed at its timeout.

- The notice is appended to the history, not put in the system prompt: it
  must still be there in later rounds, and the goal judge reads the history.
- Output goes to a log file, so a chatty command cannot fill memory and the
  model can read the progress of a running task with read_file. The notice
  carries only its head and tail.
- A task never outlives the session: close() kills what is left, whole process
  group included. It ends earlier only if the model has given it a timeout.
- Foreground commands run here too (foreground=True): the bash tool waits for
  them, and meanwhile a page can show what they write, stop them, or move them
  to the background, like Ctrl+B in Claude Code. They are no notice: their
  result is the tool's, unless they were moved.
"""

from __future__ import annotations

import contextlib
import re
import shutil
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from .notes import is_note
from .shell import read_text

NO_LIMIT = 7 * 24 * 3600  # seconds, for sandboxes that want a number
MAX_RUNNING = 8
QUIET = 600  # seconds without a word from a task, and the turn asks the model whether to go on waiting for it
NOTICE_HEAD, NOTICE_TAIL = 1000, 3000  # bytes of output quoted in a notice
SAID_EVERY = 1.0  # seconds between two looks at what the running commands write
_CONTROL = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|[\x00-\x08\x0b-\x1f\x7f]")
NOTICE_PREFIX = "[background task "  # how memory.py and the recall step spot a notice


class BackgroundError(RuntimeError):
    """The task could not be started."""


@dataclass
class Task:
    id: str
    command: str
    timeout: int | None  # seconds, then it is killed. None: it may take as long as it wants
    log: Path
    proc: subprocess.Popen
    kill: object  # callable() that ends the whole process group
    started: float = field(default_factory=time.monotonic)
    status: str = "running"  # running | completed | failed | timed out | stopped by the user
    seconds: float = 0.0
    done: bool = False  # the process has ended and status is final
    foreground: bool = False  # a bash call waits for it; its result is that call's
    left: bool = False  # the model knows that it is quiet and has not asked to wait for it: no turn stays open for it
    heard: float = field(default_factory=time.time)  # when it has last written something, or the model has asked for it
    written: int = 0  # the size of its log then
    seen: int = 0  # the size of its log when its last line was last told
    searched: dict = field(default_factory=dict)  # text -> up to where in the log wait has looked for it

    @property
    def quiet(self) -> float:
        """Seconds since it has written anything. By the size of its log: Windows brings the time of a file up to date only when it is closed."""
        with contextlib.suppress(OSError):
            if (size := self.log.stat().st_size) != self.written:
                self.written, self.heard = size, time.time()
        return time.time() - self.heard


def is_notice(message: dict) -> bool:
    """Sent in the place of the user, but by this program: a note (notes.py), or what
    stands for one in older sessions."""
    return is_note(message) or (
        message.get("role") == "user" and str(message.get("content") or "").startswith((NOTICE_PREFIX, "[goal check ", "[page check] ")))


def read_log(path: Path, head: int = NOTICE_HEAD, tail: int = NOTICE_TAIL) -> str:
    """Head and tail of a log, without loading a huge one."""
    try:
        size = path.stat().st_size
        with path.open("rb") as f:
            if size <= head + tail:
                return read_text(f.read()).strip()
            first = read_text(f.read(head), cut="end")
            f.seek(size - tail)
            last = read_text(f.read(), cut="begin")
    except OSError as e:
        return f"(log unreadable: {e})"
    return f"{first.strip()}\n\n... truncated ({size} bytes total) ...\n\n{last.strip()}"


def last_line(path: Path, longest: int = 200) -> str:
    """What a command has written last, for the line that says what goes on. A progress bar writes over its own line."""
    try:
        with path.open("rb") as f:
            f.seek(max(0, path.stat().st_size - 4096))
            text = read_text(f.read(), cut="begin")
    except OSError:
        return ""
    lines = (" ".join(_CONTROL.sub("", line).split()) for line in reversed(re.split(r"[\r\n]+", text)))
    return next(filter(None, lines), "")[:longest]


class BackgroundManager:
    """The background tasks of one session."""

    def __init__(self, runner, on_event=None, max_running: int = MAX_RUNNING):
        self.runner = runner
        self.on_event = on_event  # callback(str) for one-line status messages
        self.on_change = lambda tasks: None  # callback(describe()) when one begins, ends or goes. From any thread
        self.on_said = None  # callback({id: last line}) when one that runs has written something. From a thread
        self._listening = False
        self.max_running = max_running
        self._tasks: dict[str, Task] = {}  # running, or finished but not yet delivered
        self._counter = 0
        self._changed = threading.Condition()
        self._log_dir: Path | None = None

    @property
    def log_dir(self) -> Path | None:
        """Where the logs are that notices point the model to; None before the first task."""
        return self._log_dir

    # -- starting and finishing ------------------------------------------------

    def start(self, command: str, cwd: str, timeout: int | None = None, runner=None, foreground: bool = False) -> Task:
        """Spawn the command, on `runner` if it is not the usual one. Raises
        BackgroundError, SandboxError or OSError. How many run in the foreground is not
        limited: the model waits for them."""
        with self._changed:
            if not foreground and len(self.behind()) >= self.max_running:
                raise BackgroundError(
                    f"{self.max_running} background tasks are already running; wait for one to finish, or stop one"
                )
            if self._log_dir is None:
                self._log_dir = Path(tempfile.mkdtemp(prefix="pocket-harness-bg-"))
            self._counter += 1
            task_id = f"bg_{self._counter}"
            log = self._log_dir / f"{task_id}.log"
            with log.open("wb") as out:
                proc, kill = (runner or self.runner).spawn(command, cwd=cwd, timeout=timeout or NO_LIMIT, stdout=out)
            task = self._tasks[task_id] = Task(task_id, command, timeout, log, proc, kill, foreground=foreground)
        threading.Thread(target=self._watch, args=(task,), name=task_id, daemon=True).start()
        self.on_change(self.describe())
        self._listen()
        return task

    def describe(self) -> list[dict]:
        """For a page: those that run, and those that have ended and the model does not know it yet."""
        return [{"id": t.id, "command": t.command, "status": t.status, "log": str(t.log), "foreground": t.foreground,
                 "seconds": round(t.seconds if t.done else time.monotonic() - t.started)} for t in self.tasks()]

    def _watch(self, task: Task) -> None:
        try:
            code = task.proc.wait(timeout=task.timeout)
            status = "completed" if code == 0 else "failed"
        except subprocess.TimeoutExpired:
            status = "timed out"
            task.kill()
            task.proc.wait()
        with self._changed:
            task.seconds = time.monotonic() - task.started
            if task.status == "running":  # a stop by the user keeps its own status
                task.status = status
            task.done = True
            self._changed.notify_all()
        self.on_change(self.describe())
        if self._tasks.get(task.id) is task and not task.foreground:
            self._notify(f"{task.id} {task.status} after {task.seconds:.0f}s: {_short(task.command)}")

    def _listen(self) -> None:
        """One thread for all commands, as long as any runs: it tells what they say."""
        with self._changed:
            if self._listening or self.on_said is None:
                return
            self._listening = True
        threading.Thread(target=self._listen_loop, name="said", daemon=True).start()

    def _listen_loop(self) -> None:
        while True:
            time.sleep(SAID_EVERY)
            with self._changed:
                running = self.running()
                if not running:
                    self._listening = False
                    return
            said = {}
            for task in running:
                with contextlib.suppress(OSError):
                    if (size := task.log.stat().st_size) != task.seen:
                        task.seen = size
                        said[task.id] = last_line(task.log)
            if said:
                self.on_said(said)

    # -- state -------------------------------------------------------------------

    def tasks(self) -> list[Task]:
        with self._changed:
            return list(self._tasks.values())

    def running(self) -> list[Task]:
        return [t for t in self.tasks() if not t.done]

    def behind(self) -> list[Task]:
        """Those that run in the background."""
        return [t for t in self.running() if not t.foreground]

    def finished(self) -> list[Task]:
        """Done, and the model has not been told yet."""
        return [t for t in self.tasks() if t.done and not t.foreground]

    def find(self, task_id: str) -> Task | None:
        """One in the background that runs, or has ended and the model does not know it yet."""
        return next((t for t in self.tasks() if t.id == task_id and not t.foreground), None)

    def wait_until(self, ready, check=None):
        """Block until ready() returns something true, and return that. check() may raise, to stop the turn."""
        while not (found := ready()):
            if check is not None:
                check()
            with self._changed:
                self._changed.wait(0.2)  # a bounded wait keeps Ctrl+C working on Windows
        return found

    def wait_all(self, check=None) -> None:
        """Block until nothing is running in the background."""
        self.wait_until(lambda: not self.behind(), check)

    def collect(self, on_finished=None, tell=None) -> list[str]:
        """Notices for every finished task, each handed out once."""
        with self._changed:
            done = self.finished()
            for task in done:
                del self._tasks[task.id]
        if done:
            if on_finished:
                for task in done:
                    on_finished(task)
            self.on_change(self.describe())
            if tell is not None:
                tell([{"id": t.id, "command": t.command, "status": t.status} for t in done])
        return [self._notice(t) for t in done]

    def _notice(self, task: Task) -> str:
        code = task.proc.returncode
        detail = f", exit code {code}" if task.status in ("completed", "failed") else ""
        return (
            f"{NOTICE_PREFIX}{task.id}: {task.status}{detail}, {task.seconds:.1f}s]\n"
            "Automatic notice, not a message from the user.\n"
            f"Command: {task.command}\n"
            f"Full log: {task.log}\n"
            f"Output:\n{read_log(task.log) or '(no output)'}"
        )

    # -- the foreground ------------------------------------------------------------

    def wait_foreground(self, task: Task, seconds: float | None = None) -> str | None:
        """Until it ends: None. Or until it goes to the background: "user", who has moved it there, or
        "time", since it has taken `seconds`."""
        end = None if seconds is None else time.monotonic() + seconds
        with self._changed:
            while task.foreground and not task.done:
                left = 0.5 if end is None else min(0.5, end - time.monotonic())
                if left <= 0:
                    task.foreground = False
                    break
                self._changed.wait(left)
            else:
                return None if task.foreground else "user"
        self.on_change(self.describe())
        return "time"

    def to_background(self, task_id: str) -> bool:
        """The user does not want to wait for it: the bash call returns, and the result comes as a notice."""
        with self._changed:
            task = self._tasks.get(task_id)
            if task is None or not task.foreground or task.done:
                return False
            task.foreground = False
            self._changed.notify_all()
        self.on_change(self.describe())
        return True

    def forget(self, task: Task) -> None:
        """A command in the foreground has ended, and its call has its result."""
        with self._changed:
            if self._tasks.get(task.id) is task:
                del self._tasks[task.id]
        self.on_change(self.describe())

    # -- stopping ------------------------------------------------------------------

    def stop(self, task_id: str) -> bool:
        """The user stops one task; the model is told like for any other end."""
        with self._changed:
            task = self._tasks.get(task_id)
            if task is None or task.done or task.status != "running":
                return False
            task.status = "stopped by the user"
        task.kill()
        return True

    def end(self, task_id: str) -> str | None:
        """The model stops one that it has no use for. Returns what it has written, or None if there is no such task:
        the model knows about it now, so no notice follows."""
        with self._changed:
            task = self.find(task_id)
            if task is None:
                return None
            if not task.done:
                task.status = "stopped"
            del self._tasks[task_id]
        if not task.done:
            task.kill()
            with self._changed:
                self._changed.wait_for(lambda: task.done, timeout=5)
        self.on_change(self.describe())
        return read_log(task.log)

    def cancel_all(self) -> None:
        """Kill and forget everything, e.g. when the conversation is reset."""
        with self._changed:
            running = self.running()
            self._tasks.clear()
            self._changed.notify_all()
        for task in running:
            task.kill()
        self.on_change([])

    def close(self) -> None:
        self.cancel_all()
        if self._log_dir is not None:
            shutil.rmtree(self._log_dir, ignore_errors=True)
            self._log_dir = None

    def _notify(self, text: str) -> None:
        if self.on_event is not None:
            self.on_event(text)


def _short(command: str, limit: int = 60) -> str:
    command = " ".join(command.split())
    return command if len(command) <= limit else command[: limit - 3] + "..."
