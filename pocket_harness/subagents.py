"""What a sub-agent does, for the page.

A worker has no event stream of its own (tools/agent.py): what it says would
mix with the turn of the parent. In a window it gets a Recorder instead, which
turns its steps into subagent_* events of the parent's stream. The page lists
them beside the conversation and shows one with its steps, like the other
desktop agents do. The model sees none of it: its report is the tool's result.

    subagent_started        {id, name, task, mode}
    subagent_text           {id, text}            what it wrote between two steps
    subagent_tool_started   {id, call_id, name, arguments}
    subagent_tool_finished  {id, call_id, name, status, result, duration_ms}
    subagent_waiting        {id, waiting}         in a swarm: it has reported, and sleeps until it is called
    subagent_finished       {id, status, report, duration_ms}

A swarm (swarm.py) also has its board:

    board_opened            {members: [{name, files}]}
    board_post              {name, text}          name: a member, or user
"""

from __future__ import annotations

import contextlib
import itertools
import time

LONGEST = 4000  # characters of a text, an argument or a result that go to the page

_numbers = itertools.count(1)


def _short(value):
    if isinstance(value, str):
        return value if len(value) <= LONGEST else value[:LONGEST] + "…"
    if isinstance(value, dict):
        return {k: _short(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_short(v) for v in value[:50]]
    return value


class Recorder:
    """Stands in for the EventStream of one worker (Agent.events)."""

    def __init__(self, events, name: str | None, task: str, mode: str):
        self.id = f"sub_{next(_numbers)}"
        self._events = events
        self._text: list[str] = []
        self._began = time.monotonic()
        events.emit("subagent_started", id=self.id, name=name, task=_short(task), mode=mode)

    # -- what Agent calls ---------------------------------------------------------

    def begin_turn(self, text: str, **fields) -> None:
        pass  # subagent_started has said it

    def end_turn(self, status: str, **fields) -> None:
        self._flush()

    @contextlib.contextmanager
    def uninterrupted(self):
        yield  # as for a worker without a stream

    def emit(self, type: str, **fields) -> None:
        if type == "text_delta":
            self._text.append(fields.get("text", ""))
        elif type == "tool_started":
            self._flush()
            self._events.emit("subagent_tool_started", id=self.id, call_id=fields["call_id"], name=fields["name"],
                              arguments=_short(fields.get("arguments") or {}))
        elif type == "tool_finished":
            self._events.emit("subagent_tool_finished", id=self.id, call_id=fields["call_id"], name=fields["name"],
                              status=fields.get("status", "ok"), result=_short(str(fields.get("result", ""))),
                              duration_ms=fields.get("duration_ms", 0))
        # usage, reasoning and the rest stay with the worker

    # -- what the agent tool calls --------------------------------------------------

    def waiting(self, on: bool) -> None:
        self._flush()
        self._events.emit("subagent_waiting", id=self.id, waiting=on)

    def finished(self, status: str, report: str) -> None:
        self._flush()
        self._events.emit("subagent_finished", id=self.id, status=status, report=_short(report),
                          duration_ms=int((time.monotonic() - self._began) * 1000))

    def _flush(self) -> None:
        text = "".join(self._text).strip()
        self._text.clear()
        if text:
            self._events.emit("subagent_text", id=self.id, text=_short(text))
