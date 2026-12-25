"""Waiting, without a request to the model meanwhile, and stopping a task. They come with
the bash tool of background_bash.py.

A model that can only run commands waits with `sleep 30` and a look, again and again, and each
look is a request with the whole conversation. Here one call waits for what matters."""

import os
import re
import time
from datetime import datetime, timedelta
from typing import ClassVar

from ..attachments import failed
from ..background import read_log
from ..rest import waiting
from .base import Tool
from .bash import get_tracked_cwd

DEFAULT, MOST = 3600, 7 * 24 * 3600  # seconds
MOST_TEXT = 8 << 20  # bytes of a file that are searched at once
TAIL = 1500  # bytes of the output that go along when the time is over


class WaitTool(Tool):
    name = "wait"
    description = (
        "Wait for something, at no cost, instead of sleep or looking again and again: for a background task to end, for `text` in its "
        "output, for a file to appear or change (or to contain `text`), or for a time. Without task and file: for any background task. "
        "Returns early when a background task ends or the user writes."
    )
    parameters: ClassVar[dict] = {
        "type": "object",
        "properties": {
            "task": {"type": "string", "description": "A background task, like bg_1"},
            "text": {"type": "string", "description": "Text or regular expression to wait for in the output of the task, or in the file"},
            "file": {"type": "string", "description": "Path of a file"},
            "seconds": {"type": "integer", "description": f"At most so long (default {DEFAULT})"},
            "until": {"type": "string", "description": "Or until this local time: HH:MM or YYYY-MM-DD HH:MM"},
        },
        "required": [],
    }
    _agent = None  # set by Agent.__init__

    def execute(self, task: str = "", text: str = "", file: str = "", seconds: int | None = None, until: str = "") -> str:
        agent, manager = self._agent, self._agent.background
        job = manager.find(task) if task else None
        if task and job is None:
            running = ", ".join(t.id for t in manager.behind()) or "none"
            return failed(f"Error: no background task {task} runs. If it has ended, its result was sent to you. Running: {running}")
        if text and not (task or file):
            return failed("Error: text needs a task or a file to look in")
        if not (task or file or seconds or until) and not manager.behind() and not manager.finished():
            return failed("Error: nothing runs in the background. Say what to wait for: file, seconds or until")
        try:
            end = _moment(until) if until else time.time() + min(max(seconds or DEFAULT, 1), MOST)
        except ValueError:
            return failed(f"Error: until needs HH:MM or YYYY-MM-DD HH:MM, not {until!r}")
        if file:
            file = os.path.join(get_tracked_cwd() or os.getcwd(), os.path.expanduser(file))
            if agent.permission is not None and (refusal := agent.permission.check("read_file", {"file_path": file}, agent.review_history)):
                return failed(refusal)
        if job is not None:  # the model wants it, however quiet it is
            job.left, job.heard = False, time.time()
        before = _state(file)
        ended = {t.id for t in manager.finished()}  # among them may be one from before this step, which the model has not seen either

        def ready() -> str:
            if text and (line := _in_task(job, text) if job is not None else _in_file(file, text)) is not None:
                return f"It is there: {line}"
            if file and not text and _state(file) != before:
                return f"{file} " + ("is there now" if before is None else "is gone" if _state(file) is None else "has changed")
            if now := [t.id for t in manager.finished()]:
                missing = f" The text did not appear in {job.id}." if text and job is not None and job.done else ""
                return f"{', '.join(now)} {'has' if len(now) == 1 else 'have'} ended, the result follows.{missing}"
            if agent.called is not None and agent.called() == "message":
                return "The user has written something, it follows."
            if not (task or file or seconds or until) and not manager.behind():
                return "Nothing runs in the background any more."
            return "The time is over." if time.time() >= end else ""

        began = time.time()
        if ended or not (found := ready()):
            waits_for = [job] if job is not None else [] if file or seconds or until else manager.behind()
            with waiting(agent, waits_for, text=text, file=file, until=end if seconds or until else None):
                found = manager.wait_until(ready, agent._checkpoint)
        said = f"{found} (waited {time.time() - began:.0f}s)"
        if job is not None and not job.done and not found.startswith("It is there"):
            said += f"\n{job.id} still runs. The end of its output:\n{read_log(job.log, 0, TAIL) or '(none yet)'}"
        return said


class StopTaskTool(Tool):
    name = "stop_task"
    description = "Stop a background task that hangs, never ends by itself or is not needed any more. Returns what it has written."
    parameters: ClassVar[dict] = {
        "type": "object",
        "properties": {"task": {"type": "string", "description": "Like bg_1"}},
        "required": ["task"],
    }
    _agent = None  # set by Agent.__init__

    def execute(self, task: str) -> str:
        said = self._agent.background.end(task)
        if said is None:
            return failed(f"Error: no background task {task} runs. If it has ended, its result was sent to you.")
        return f"Stopped {task}. Output:\n{said or '(none)'}"


def _moment(text: str) -> float:
    """HH:MM is the next time that the clock shows this."""
    text = text.strip().replace("T", " ")
    for form in ("%H:%M", "%H:%M:%S"):
        try:
            clock = datetime.strptime(text, form).time()
        except ValueError:
            continue
        now = datetime.now()
        at = datetime.combine(now.date(), clock)
        return (at if at > now else at + timedelta(days=1)).timestamp()
    return datetime.fromisoformat(text).timestamp()


def _state(file: str) -> tuple | None:
    try:
        found = os.stat(file)
    except (OSError, ValueError):
        return None
    return found.st_mtime_ns, found.st_size


def _find(data: bytes, text: str) -> tuple[str, int] | None:
    """The line with the text, as it is or as a regular expression, and where in the data it ends."""
    words = data.decode("utf-8", "replace")
    at = words.find(text)
    if at < 0:
        try:
            match = re.search(text, words, re.MULTILINE)
        except re.error:
            return None
        if match is None:
            return None
        at = match.start()
    end = words.find("\n", at)
    end = len(words) if end < 0 else end + 1
    return words[words.rfind("\n", 0, at) + 1:end].strip()[:500], len(words[:end].encode("utf-8"))


def _read_from(file, start: int) -> bytes:
    try:
        with open(file, "rb") as f:
            f.seek(start)
            return f.read(MOST_TEXT)
    except (OSError, ValueError):
        return b""


def _in_task(task, text: str) -> str | None:
    """What was found once does not count again: a server that builds after each change says the same each time."""
    start = task.searched.get(text, 0)
    data = _read_from(task.log, start)
    found = _find(data, text)
    if found is not None:
        task.searched[text] = start + found[1]
        return found[0]
    if len(data) == MOST_TEXT:  # nothing in this part. The text may stand across its end
        task.searched[text] = start + MOST_TEXT - 4096
    return None


def _in_file(file: str, text: str) -> str | None:
    found = _find(_read_from(file, max(0, (_state(file) or (0, 0))[1] - MOST_TEXT)), text)
    return found[0] if found is not None else None
