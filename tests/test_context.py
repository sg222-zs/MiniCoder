"""Making room: rarely, and without losing what matters."""

import json

import pytest

from minicoder import Agent, outputs, session
from minicoder.context import CLEARED, ContextManager, estimate_tokens
from minicoder.llm import LLMResponse
from minicoder.notes import is_note
from tests.conftest import get_tool


class _LLM:
    model, estimated_cost = "fake", None
    total_prompt_tokens = total_completion_tokens = 0

    def __init__(self, reply="## Goal\nthe summary"):
        self.requests, self.reply = [], reply

    def chat(self, messages, tools=None, on_token=None, on_reasoning=None):
        self.requests.append((list(messages), tools))
        if isinstance(self.reply, Exception):
            raise self.reply
        return LLMResponse(content=self.reply)


def step(i, size, name="read_file"):
    """One call and its result of about `size` tokens."""
    return [
        {"role": "assistant", "content": None, "tool_calls": [
            {"id": "call_0", "type": "function", "function": {"name": name, "arguments": json.dumps({"n": i})}}]},
        {"role": "tool", "tool_call_id": "call_0", "content": f"result {i} " + "word " * int(size * 3.4 / 5)},
    ]


def valid(messages):
    """Would a service take it? Each result follows the call it belongs to."""
    return all(m["role"] != "tool" or messages[i - 1]["role"] == "tool" or messages[i - 1].get("tool_calls")
               for i, m in enumerate(messages))


def test_a_long_conversation_is_cleared_once_and_the_latest_results_stay():
    """The example of the plan: 300,000 tokens are read, one file after another."""
    context, llm, messages = ContextManager(max_tokens=300_000), _LLM(), [{"role": "user", "content": "read all"}]
    cleanings = 0
    for i in range(150):
        messages += step(i, 2000)
        before = list(messages)
        if context.maybe_compress(messages, llm):
            cleanings += 1
            assert context.used(messages) <= 150_000
            assert messages[-20:] == before[-20:]  # ten calls with their results
    assert cleanings == 1 and llm.requests == []
    assert messages[0]["content"] == "read all" and messages[2]["content"] == CLEARED


def test_below_the_threshold_nothing_is_touched():
    context, messages = ContextManager(max_tokens=512_000), [{"role": "user", "content": "go"}]
    for i in range(150):
        messages += step(i, 2000)
        before = json.dumps(messages)
        assert not context.maybe_compress(messages, _LLM())
        assert json.dumps(messages) == before


def _talk(rounds, size=1000):
    return [m for i in range(rounds) for m in (
        {"role": "user", "content": f"wish {i}"}, {"role": "assistant", "content": f"answer {i} " + "word " * int(size * 0.68)})]


def test_the_summary_is_asked_for_at_the_end_of_the_conversation_itself():
    context, llm = ContextManager(max_tokens=20_000), _LLM()
    messages, system, tools = _talk(17), {"role": "system", "content": "S"}, [{"a": "tool"}]
    before = list(messages)
    assert context.maybe_compress(messages, llm, system, tools)
    [(asked, with_tools)] = llm.requests
    assert asked[:-1] == [system, *before] and with_tools is tools  # so the service has all of it in its cache
    assert is_note(asked[-1], "summary")
    assert context.has_summary_prefix(messages) and "the summary" in messages[0]["content"]
    assert "- wish 0\n- wish 1\n" in messages[0]["content"]
    assert messages[-2:] == before[-2:] and context.used(messages) < 10_000


def test_loaded_skills_survive():
    context = ContextManager(max_tokens=20_000)
    messages = [*step(0, 900, "load_skill"), *_talk(17)]
    skill = messages[1]["content"]
    for _ in range(2):
        assert context.maybe_compress(messages, _LLM())
        assert sum(skill in str(m["content"]) for m in messages) == 1
        assert is_note(messages[2], "skill")
        messages += _talk(17)


def test_without_an_answer_there_is_still_a_summary():
    for reply in (RuntimeError("no connection"), ""):
        context, messages = ContextManager(max_tokens=20_000), _talk(17)
        messages[1]["content"] += "\nsaw src/app.py\nError: boom"
        assert context.maybe_compress(messages, _LLM(reply))
        head = messages[0]["content"]
        assert "src/app.py" in head and "Error: boom" in head and "wish 3" in head
        messages += _talk(17)
        context.maybe_compress(messages, _LLM(reply))
        assert "src/app.py" in messages[0]["content"]  # the one before is carried along


def test_on_request_the_model_reads_everything_and_an_error_changes_nothing():
    messages = [*_talk(1), *(m for i in range(15) for m in step(i, 500)), {"role": "assistant", "content": "done"}]
    before = json.dumps(messages)
    for reply in (RuntimeError("no connection"), ""):
        with pytest.raises(RuntimeError):
            ContextManager().maybe_compress(messages, _LLM(reply), force=True)
        assert json.dumps(messages) == before
    llm = _LLM()
    assert ContextManager().maybe_compress(messages, llm, force=True)
    assert CLEARED not in str(llm.requests)  # the old results are still there for the summary
    assert "the summary" in messages[0]["content"] and len(messages) == 3


def test_results_too_large_for_a_small_context_are_cut_not_lost():
    context, messages = ContextManager(max_tokens=10_000), [{"role": "user", "content": "go"}, *step(0, 30_000)]
    context.maybe_compress(messages, _LLM())
    assert context.used(messages) <= 8_500 and valid(messages)
    assert "result 0" in messages[-1]["content"] and "truncated" in messages[-1]["content"]


def test_all_sizes_leave_a_valid_conversation():
    for size in (50, 400, 3000):
        for count in (3, 12, 40):
            messages = _talk(3)
            for i in range(count):
                messages += step(i, size)
            context = ContextManager(max_tokens=10_000)
            context.maybe_compress(messages, _LLM())
            assert valid(messages) and context.used(messages) <= 8_500


def test_thinking_that_is_sent_back_counts():
    message = {"role": "assistant", "content": None, "reasoning_content": "hm " * 1000}
    assert estimate_tokens([message]) > 500


def test_the_count_of_the_service_corrects_the_estimate():
    context, messages = ContextManager(), _talk(5)
    context.overhead = 1000
    estimate = context.used(messages)
    assert estimate == 1000 + estimate_tokens(messages)
    context.calibrate(messages, int(estimate * 1.5))
    assert abs(context.used(messages) - estimate * 1.5) < 5
    context.calibrate(messages, 0)  # it did not say
    assert abs(context.used(messages) - estimate * 1.5) < 5


def test_the_mode_and_the_tasks_are_told_again_after_a_summary():
    agent = Agent(llm=_LLM(), tools=[get_tool("todo_write")], max_context_tokens=20_000)
    agent.plan_mode = True
    agent._todo._tasks = [{"content": "look", "status": "pending"}]
    try:
        agent.messages = _talk(17)
        agent.chat("go on")
        kept = [m["content"] for m in agent.messages if is_note(m)]
        assert any("# Plan mode" in k for k in kept) and any("1. [pending] look" in k for k in kept)
    finally:
        agent._todo._tasks = []


def test_the_list_still_shows_how_a_compacted_conversation_began(tmp_path, monkeypatch):
    monkeypatch.setattr(session, "SESSIONS_DIR", tmp_path)
    messages = _talk(17)
    session.save_session(messages, "m", "a")
    for _ in range(2):
        assert ContextManager(max_tokens=20_000).maybe_compress(messages, _LLM())
        session.save_session(messages, "m", "a")
        session.set_session_pinned("a", True)
        assert session.list_sessions()[0]["preview"] == "wish 0"
        messages += _talk(17)
    session.set_session_title("a", "named")
    assert session.read_session("a").first == "wish 0"
    compacted = _talk(17)
    ContextManager(max_tokens=20_000).maybe_compress(compacted, _LLM())
    session.save_session(compacted, "m", "b")  # from before this was kept
    assert next(s for s in session.list_sessions() if s["id"] == "b")["preview"] == "wish 0"


# -- long results --------------------------------------------------------------------------


def test_a_long_output_is_kept_in_a_file_that_grep_finds():
    command = "python3 -c \"print('\\n'.join(f'line {i}' for i in range(9000)))\""
    shown = get_tool("bash").execute(command=command)
    assert len(shown) < 10_000 and "line 0" in shown and "line 8999" in shown and "line 4000\n" not in shown
    [path] = outputs.folder().glob("*.txt") if len(list(outputs.folder().glob("*.txt"))) == 1 else [max(outputs.folder().glob("*.txt"), key=lambda p: p.stat().st_mtime)]
    assert str(path) in shown
    assert ":4001:" in get_tool("grep").execute(pattern="^line 4000$", path=str(path))


def test_read_file_stops_early_and_says_where_to_go_on(tmp_path):
    file = tmp_path / "long.txt"
    file.write_text("\n".join("word " * 100 for _ in range(1500)))
    first = get_tool("read_file").execute(str(file))
    assert estimate_tokens([{"content": first}]) < 25_000
    start = int(first.rsplit("offset=", 1)[1].rstrip(")"))
    second = get_tool("read_file").execute(str(file), offset=start)
    assert second.startswith(f"{start}\t") and first.splitlines()[-2].startswith(f"{start - 1}\t")
    (tmp_path / "one.js").write_text("a = 1; " * 50_000)
    line = get_tool("read_file").execute(str(tmp_path / "one.js"))
    assert estimate_tokens([{"content": line}]) < 25_000 and "too long" in line
