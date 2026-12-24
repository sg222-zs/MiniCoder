"""Background bash commands: start now, hear about the result later.

A foreground bash call blocks the whole loop until it returns. With
MINICODER_BACKGROUND=1 the bash tool takes run_in_background=true: the call
returns a task id at once, a thread waits for the process, and the result
enters the conversation as a notice before the next model call (see
docs/改造方案.md section 8.F; modelled on learn-claude-code s11).

- The notice is appended to the history, not put in the system prompt: it
  must still be there in later rounds, and the goal judge reads the history.
- Output goes to a log file, so a chatty command cannot fill memory and the
  model can read the progress of a running task with read_file. The notice
  carries only its head and tail.
- A task never outlives the session: every one has a timeout, and close()
  kills what is left, whole process group included.
- Foreground commands run here too (foreground=True): the bash tool waits for
  them, and meanwhile a page can show what they write, stop them, or move them
  to the background, like Ctrl+B in Claude Code. They are no notice: their
  result is the tool's, unless they were moved.
"""

from __future__ import annotations

import shutil
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from .notes import is_note
from .shell import read_text

DEFAULT_TIMEOUT = 600
MAX_RUNNING = 4
NOTICE_HEAD, NOTICE_TAIL = 1000, 3000  # bytes of output quoted in a notice
NOTICE_PREFIX = "[background task "  # how memory.py and the recall step spot a notice


class BackgroundError(RuntimeError):
    """The task could not be started."""


@dataclass
class Task:
    id: str
    command: str
    timeout: int
    log: Path
    proc: subprocess.Popen
    kill: object  # callable() that ends the whole process group
    started: float = field(default_factory=time.monotonic)
    status: str = "running"  # running | completed | failed | timed out | stopped by the user
    seconds: float = 0.0
    done: bool = False  # the process has ended and status is final
    foreground: bool = False  # a bash call waits for it; its result is that call's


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


class BackgroundManager:
    """The background tasks of one session."""

    def __init__(self, runner, on_event=None, max_running: int = MAX_RUNNING):
        self.runner = runner
        self.on_event = on_event  # callback(str) for one-line status messages
        self.on_change = lambda tasks: None  # callback(describe()) when one begins, ends or goes. From any thread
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

    def start(self, command: str, cwd: str, timeout: int = DEFAULT_TIMEOUT, runner=None, foreground: bool = False) -> Task:
        """Spawn the command, on `runner` if it is not the usual one. Raises
        BackgroundError, SandboxError or OSError. One in the foreground has no limit:
        the model waits for it."""
        with self._changed:
            if not foreground and len([t for t in self.running() if not t.foreground]) >= self.max_running:
                raise BackgroundError(
                    f"{self.max_running} background tasks are already running; wait for one to finish"
                )
            if self._log_dir is None:
                self._log_dir = Path(tempfile.mkdtemp(prefix="pocket-harness-bg-"))
            self._counter += 1
            task_id = f"bg_{self._counter}"
            log = self._log_dir / f"{task_id}.log"
            with log.open("wb") as out:
                proc, kill = (runner or self.runner).spawn(command, cwd=cwd, timeout=timeout, stdout=out)
            task = self._tasks[task_id] = Task(task_id, command, timeout, log, proc, kill, foreground=foreground)
        threading.Thread(target=self._watch, args=(task,), name=task_id, daemon=True).start()
        self.on_change(self.describe())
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

    # -- state -------------------------------------------------------------------

    def tasks(self) -> list[Task]:
        with self._changed:
            return list(self._tasks.values())

    def running(self) -> list[Task]:
        return [t for t in self.tasks() if not t.done]

    def finished(self) -> list[Task]:
        """Done, and the model has not been told yet."""
        return [t for t in self.tasks() if t.done and not t.foreground]

    def wait_all(self, check=None) -> None:
        """Block until nothing is running in the background. Bounded by the task timeouts."""
        def running():
            return [t for t in self.running() if not t.foreground]
        with self._changed:
            if not running():
                return
            self._notify(f"waiting for {', '.join(t.id for t in running())}")
            while running():
                if check is not None:
                    check()
                self._changed.wait(0.2)  # a bounded wait keeps Ctrl+C working on Windows

    def collect(self, on_finished=None) -> list[str]:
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

    def wait_foreground(self, task: Task) -> bool:
        """Until it ends, or the user moves it to the background: then True."""
        with self._changed:
            while task.foreground and not task.done:
                self._changed.wait(0.5)
            return not task.foreground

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
