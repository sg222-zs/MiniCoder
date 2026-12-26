"""The loop of one turn, after Pi's runLoop (pi-agent-core, agent-loop.ts).

    prepare ──> stream ──┬─ cut off ──> cut_off ──────────────┐
       ^                 ├─ tool calls ──> run_tools ─────────┤ (True: going in circles, stop)
       │                 └─ text ──> finish ── None: answer ──┼──> done   (also ANSWERED: a text with a card beside it)
       │                                  └─ "retry" ─────────┤
       └──────────────────────────────────────────────────────┘

The loop only decides what comes next. Everything else is a hook that the
Agent supplies, each with one job, the way Pi's AgentLoopConfig does it:

    Hooks.prepare    Pi: prepareNextTurn, getSteeringMessages, prepareRequest
                     make room in the context, then take in what arrived meanwhile
    Hooks.stream     Pi: streamAssistantResponse (transformContext, convertToLlm)
                     one model request; attachments.to_api() is the convertToLlm
    Hooks.run_tools  Pi: executeToolCalls (beforeToolCall, execute, afterToolCall)
                     see execution.py
    Hooks.cut_off    Pi: failToolCallsFromTruncatedMessage
    Hooks.finish     Pi: finishTurn; checks that may send the model back to work

Each round requests a response, then commits that exact response once. No
round can submit replacement arguments or retry a response after an exception.
"""
from collections.abc import Callable
from dataclasses import dataclass, field

from .llm import LLMResponse

MAX_CUTS = 3
ANSWERED = "answered"  # from run_tools: the reply was written beside the calls, and they need no other


@dataclass
class Hooks:
    prepare: Callable[[], None]
    stream: Callable[[], LLMResponse]
    run_tools: Callable[[LLMResponse], bool | str]  # True when going in circles, or ANSWERED
    cut_off: Callable[[LLMResponse], None]
    finish: Callable[[LLMResponse], str | None]  # None accepts; "retry" starts the text over; other: keep the text


@dataclass
class Turn:
    remaining: float  # model calls that are left, math.inf without a limit
    hooks: Hooks
    pending: LLMResponse | None = field(default=None, init=False)
    answer: str | None = field(default=None, init=False)
    status: str = field(default="done", init=False)
    _cuts: int = field(default=0, init=False)
    _prefix: str = field(default="", init=False)

    def next_response(self) -> LLMResponse:
        if self.pending is not None or self.answer is not None or self.remaining <= 0:
            raise RuntimeError("Unexpected model request")
        self.remaining -= 1
        self.hooks.prepare()
        self.pending = self.hooks.stream()
        return self.pending

    def commit(self) -> None:
        response, self.pending = self.pending, None
        if response is None:
            raise RuntimeError("No pending model response")
        if response.cut_off:
            self._cut_off(response)
        elif response.tool_calls:
            why = self.hooks.run_tools(response)
            if why == ANSWERED:
                self._finish(response)
                return
            self._cuts, self._prefix = 0, ""
            if why:  # True, or a status of its own
                self.status = why if isinstance(why, str) else "circling"
                self.answer = "(stopped: many steps without anything new)"
        else:
            self._finish(response)

    def _finish(self, response: LLMResponse) -> None:
        self._cuts = 0
        decision = self.hooks.finish(response)
        if decision is None:
            self.answer = self._prefix + response.content
        elif decision == "retry":
            self._prefix = ""

    def _cut_off(self, response: LLMResponse) -> None:
        """A text that reached the limit goes on in the next reply; tool calls are dropped."""
        self._cuts += 1
        self.hooks.cut_off(response)
        self._prefix = "" if response.tool_calls or response.looped else self._prefix + response.content
        if self._cuts > MAX_CUTS:
            self.status = "cut_off"
            self.answer = f"{self._prefix}\n(stopped: {self._cuts} replies in a row reached the output limit)".strip()

    def run(self) -> str:
        while self.remaining > 0 and self.answer is None:
            self.next_response()
            self.commit()
        if self.answer is None:
            self.status = "max_rounds"
            return "(reached maximum tool-call rounds)"
        return self.answer
