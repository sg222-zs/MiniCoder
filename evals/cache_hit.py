"""How much of what we send could come from the service's cache? No model and no key needed.

A scripted conversation runs through the real Agent: four messages of the user, 60 model
calls, memory on, a task list that changes, a switch to auto mode. Each request is compared
with the one before. What both begin with is what a service can take from its cache, so the
result is the best case: a real service also forgets, and caches in blocks.

    python evals/cache_hit.py
"""

import json
import os
import tempfile
from pathlib import Path

from minicoder import Agent
from minicoder.context import _approx_tokens
from minicoder.llm import LLMResponse, ToolCall
from minicoder.memory import Memory, Record
from minicoder.permissions import Permission
from minicoder.tools import ALL_TOOLS

CALLS_PER_TURN = 15


class Scripted:
    """Reads a file in most calls and updates its task list in every fourth."""

    model, estimated_cost = "scripted", None
    total_prompt_tokens = total_completion_tokens = 0

    def __init__(self, file: Path):
        self.file, self.calls, self.requests, self.turn = file, 0, [], 0

    def chat(self, messages, tools=None, **_):
        if tools is None:
            return LLMResponse(content=f"[{self.turn % 4}]")  # which memory to recall
        self.requests.append(json.dumps(tools, ensure_ascii=False) + "".join(json.dumps(m, ensure_ascii=False) for m in messages))
        self.calls += 1
        if self.calls % CALLS_PER_TURN == 0:
            return LLMResponse(content="Done, the tests pass. " * 20)
        if self.calls % 4 == 1:
            tasks = [{"content": f"step {n}", "status": "done" if n < self.calls // 4 else "pending"} for n in range(16)]
            return LLMResponse(tool_calls=[ToolCall(f"c{self.calls}", "todo_write", {"tasks": tasks})])
        start = self.calls * 40 % 900 + 1
        return LLMResponse(tool_calls=[ToolCall(f"c{self.calls}", "read_file", {"file_path": str(self.file), "offset": start, "limit": 120})])


def hit_rate(requests: list[str]) -> float:
    hit = total = 0
    before = ""
    for request in requests:
        total += _approx_tokens(request)
        hit += _approx_tokens(os.path.commonprefix([before, request]))
        before = request
    return hit / total


def main() -> None:
    with tempfile.TemporaryDirectory() as folder:
        file = Path(folder) / "module.py"
        file.write_text("\n".join(f"    value_{n} = compute(item, {n})  # step {n}" for n in range(1100)))
        memory = Memory(folder, root=Path(folder) / "memory", extract=False)
        for n in range(4):
            memory.user.write(Record(f"note-{n}", "user", f"habit {n}", f"The user prefers way {n}. " * 8))
        llm, permission = Scripted(file), Permission(mode="review")
        agent = Agent(llm=llm, tools=[t for t in ALL_TOOLS if t.name != "agent"], permission=permission, memory=memory)
        for turn in range(4):
            llm.turn = turn
            if turn == 2:
                permission.mode = "auto"
            agent.chat(f"Please do part {turn} of the work.")
    sent = sum(map(_approx_tokens, llm.requests))
    print(f"{len(llm.requests)} requests, about {sent:,} tokens of input, {hit_rate(llm.requests):.0%} could come from the cache")


if __name__ == "__main__":
    main()
