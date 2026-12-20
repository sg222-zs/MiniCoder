"""Offline sensitivity check for U12. Run from the repo with python -m evals.compaction.

The workload and summary are deliberately deterministic. Counts are estimates,
not provider bills, and retrieval is explicitly requested, not inferred by a model.
"""
import json

from minicoder import Agent, constraints
from minicoder.attachments import to_api
from minicoder.context import ContextManager, estimate_tokens
from minicoder.host.history import search
from minicoder.llm import LLMResponse
from minicoder.notes import is_note, told


class Window(ContextManager):
    def __init__(self, size, trigger):
        super().__init__(size)
        self.trigger = trigger

    @property
    def compaction_thresholds(self):
        return int(self.max_tokens * self.trigger), super().compaction_thresholds[1]


class Model:
    model = "scripted"
    total_prompt_tokens = total_completion_tokens = 0

    def __init__(self):
        self.summaries = self.requests = 0
        self.expected = "keep refunds unchanged"

    def chat(self, messages, on_token=None, **_):
        self.total_prompt_tokens += estimate_tokens(to_api(messages)[0])
        if is_note(messages[-1], "summary"):
            self.summaries += 1
            return LLMResponse(content="Previous progress. Look up exact evidence from history.")
        assert self.expected in told(messages, "constraints")
        self.requests += 1
        reply = f"evidence-{self.requests:03d} " + "word " * 350
        if on_token:
            on_token(reply)
        return LLMResponse(content=reply)


def replay(size, trigger):
    model, events = Model(), []
    agent = Agent(model, tools=[], on_event=events.append, max_context_tokens=size)
    overhead = agent.context.overhead
    agent.context = Window(size, trigger)
    agent.context.overhead = overhead
    for index in range(150):
        if index == 74:
            model.expected = "documentation only"
        text = f"/pin scope {model.expected}" if index in (0, 74) else f"Inspect row {index}"
        agent.chat(text, message_id=f"row-{index}")
    assert constraints.current(agent.messages)["scope"]["id"] == "row-74"
    assert search(events, None, {"query": "evidence-001"})[0]["source"] == "assistant"
    return {"window": size, "trigger": trigger, "requests": model.requests, "summaries": model.summaries,
            "estimated_input_including_summaries": model.total_prompt_tokens,
            "old_evidence_in_window": "evidence-001" in str(agent.messages)}


if __name__ == "__main__":
    print(json.dumps([replay(size, trigger) for size in (8192, 32768, 65536) for trigger in (0.6, 0.7, 0.8)], indent=2))
