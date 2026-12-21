"""Offline scripted demo: watch the full agent loop with no API key.

    python -m pocket_harness.demo

Runs one scripted task through the real Agent loop with a ScriptedLLM, so the
thought -> tool call -> observation cycle happens exactly as it would against
a live model. ScriptedLLM is also the scripted model of the tests.
"""

import json
import tempfile
from pathlib import Path

from .agent import Agent
from .llm import LLMResponse, ToolCall


class ScriptedLLM:
    """Deterministic offline LLM for demos and smoke tests.

    Plays back a list of LLMResponse turns, one per chat() call, streaming
    each turn's content through on_token. Running out of turns is an error,
    not a silent hang, so a broken loop shows up immediately.
    """

    total_prompt_tokens = 0
    total_completion_tokens = 0

    def __init__(self, script: list[LLMResponse], model: str = "scripted-demo"):
        self._turns = list(script)
        self.model = model

    def chat(self, messages, tools=None, on_token=None, on_reasoning=None, max_tokens=None) -> LLMResponse:
        if not self._turns:
            raise RuntimeError("ScriptedLLM ran out of turns")
        resp = self._turns.pop(0)
        if on_token and resp.content:
            on_token(resp.content)
        self.total_completion_tokens += len(resp.content.split())
        return resp

_TASK = (
    "Write a Python function `fib(n)` in fib.py returning the nth Fibonacci "
    "number, add a pytest file, then run the tests."
)


def _script(workdir: Path) -> list[LLMResponse]:
    fib_py = (
        "def fib(n):\n"
        "    if n < 2:\n"
        "        return n\n"
        "    a, b = 0, 1\n"
        "    for _ in range(2, n + 1):\n"
        "        a, b = b, a + b\n"
        "    return b\n"
    )
    test_py = (
        "from fib import fib\n"
        "\n"
        "def test_fib():\n"
        "    assert fib(0) == 0\n"
        "    assert fib(1) == 1\n"
        "    assert fib(10) == 55\n"
    )
    return [
        LLMResponse(
            content="I'll write fib.py with an iterative implementation.",
            tool_calls=[ToolCall(id="c1", name="write_file", arguments={"file_path": str(workdir / "fib.py"), "content": fib_py})],
        ),
        LLMResponse(
            content="Now the test file covering the base cases and fib(10).",
            tool_calls=[ToolCall(id="c2", name="write_file", arguments={"file_path": str(workdir / "test_fib.py"), "content": test_py})],
        ),
        LLMResponse(
            content="Running the tests.",
            tool_calls=[ToolCall(id="c3", name="bash", arguments={"command": f"cd {workdir} && python -m pytest test_fib.py -q"})],
        ),
        LLMResponse(
            content="All three assertions pass. `fib` is iterative, and the test covers the base cases plus fib(10) == 55."
        ),
    ]


def run_demo() -> int:
    workdir = Path(tempfile.mkdtemp(prefix="pocket-harness-demo-"))
    agent = Agent(llm=ScriptedLLM(_script(workdir)))

    print(f"Pocket Harness demo (offline)\n\n{_TASK}\n")
    result = agent.chat(_TASK, on_tool=lambda name, args: print(f"tool: {name} {json.dumps(args, ensure_ascii=False)[:80]}"))
    print(f"\n{result}\n\nworkspace kept at {workdir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(run_demo())
