"""Replies that are cut off, requests that are too long, and how we learn about both."""

import json
from types import SimpleNamespace as NS

import pytest
from openai import BadRequestError

from minicoder import Agent, limits
from minicoder.anthropic_api import httpx
from minicoder.demo import ScriptedLLM
from minicoder.limits import ContextTooLong, context_in, output_in
from minicoder.llm import LLM, LLMResponse, ToolCall, purpose
from minicoder.notes import is_note
from minicoder.tools.write import WriteFileTool
from tests.conftest import get_tool


@pytest.mark.parametrize(("message", "asked", "limit"), [
    ("Error code: 400 - Invalid max_tokens value, the valid range of max_tokens is [1, 8192]", 32000, 8192),
    ("max_tokens is too large: 32000. This model supports at most 16384 completion tokens, whereas you provided 32000.", 32000, 16384),
    ("max_tokens: 64000 > 8192, which is the maximum allowed number of output tokens for claude-3-5-sonnet-20241022", 64000, 8192),
    ("Range of max_tokens should be [1, 8,192]", 32000, 8192),
    ("Invalid 'max_tokens': integer above maximum value. Expected a value <= 4096, but got 32000 instead.", 32000, 4096),
    (("Error code: 400 - Unsupported parameter: 'max_tokens' is not supported with this model. Use 'max_completion_tokens' "
     "instead. (request id: 4af3-9911-aa)"), 32000, None),
    ("temperature must be at most 2, got 900", 32000, None),
])
def test_the_output_limit_is_read_from_the_error(message, asked, limit):
    assert output_in(message, asked, "claude-3-5-sonnet-20241022") == limit


@pytest.mark.parametrize(("message", "limit"), [
    (("This model's maximum context length is 131072 tokens. However, you requested 140000 tokens (108000 in the messages, "
     "32000 in the completion)."), 131072),
    ("prompt is too long: 210000 tokens > 200000 maximum", 200000),
    ("input length and `max_tokens` exceed context limit: 190000 + 32000 > 200000, decrease input length or `max_tokens`", 200000),
    ("The input token count (1200000) exceeds the maximum number of tokens allowed (1048576).", 1048576),
    ("Range of input length should be [1, 129024]", 129024),
    ("Invalid request: Your request exceeded model token limit: 262144", 262144),
    ("max_tokens is too large: 32000. This model supports at most 16384 completion tokens", None),
])
def test_the_context_length_is_read_from_the_error(message, limit):
    assert context_in(message) == limit


class _Service:
    """Behind a real LLM. Answers are functions of the request: a text, a call, or an error message."""

    def __init__(self, *answers):
        self.answers, self.seen = list(answers), []
        self.llm = LLM("m", "k", "http://one.test/v1", max_tokens=32_000)
        self.llm.client = NS(base_url="http://one.test/v1", chat=NS(completions=self))

    def create(self, **params):
        self.seen.append({**params, "messages": json.loads(json.dumps(params["messages"]))})
        answer = self.answers.pop(0)(params)
        if isinstance(answer, str) and answer.startswith("400 "):
            raise BadRequestError(answer[4:], response=httpx.Response(400, request=httpx.Request("POST", "http://one.test")), body=None)
        return iter(answer if isinstance(answer, list) else text(answer)(params))


def chunk(finish=None, usage=None, **delta):
    return NS(usage=usage, choices=[NS(finish_reason=finish, delta=NS(content=delta.get("content"), tool_calls=delta.get("tool_calls")))])


def text(content, finish="stop", **usage):
    return lambda params: [chunk(content=content), chunk(finish=finish, usage=NS(prompt_tokens=100, completion_tokens=5, **usage))]


def call(arguments, finish="tool_calls", before=None):
    function = NS(name="write_file", arguments=arguments)
    return lambda params: [chunk(content=before), chunk(tool_calls=[NS(index=0, id="c", function=function)]), chunk(finish=finish)]


def test_a_rejected_max_tokens_is_corrected_and_remembered():
    def picky(params):
        return "400 the valid range of max_tokens is [1, 8192]" if params["max_tokens"] > 8192 else "hi"

    service = _Service(picky, picky, picky)
    assert service.llm.chat([{"role": "user", "content": "x"}]).content == "hi"
    service.llm.chat([{"role": "user", "content": "x"}])
    assert [r["max_tokens"] for r in service.seen] == [32_000, 8192, 8192]
    again = _Service(picky)  # another conversation
    again.llm.chat([{"role": "user", "content": "x"}])
    assert again.seen[0]["max_tokens"] == 8192
    again.llm.connect("k", "http://two.test/v1")  # the same name there may be another model
    assert again.llm.output_cap(32_000) == 32_000


def test_what_was_learned_is_forgotten_after_a_while(monkeypatch):
    limits.remember("h m", output=10)
    limits.remember("h m", context=20)
    assert limits.recall("h m") == {"output": 10, "context": 20}
    monkeypatch.setattr(limits, "ASK_AGAIN", -1)
    assert limits.recall("h m") == {}


def test_the_reply_gives_way_if_only_it_is_too_long():
    service = _Service(lambda p: "400 maximum context length is 32768 tokens. However, you requested 33000 tokens", text("hi"))
    assert service.llm.chat([{"role": "user", "content": "x"}]).content == "hi"
    assert service.seen[1]["max_tokens"] == 32768 // 5


def test_a_conversation_that_is_too_long_is_shortened_and_sent_again():
    service = _Service(lambda p: "400 maximum context length is 32768 tokens", text("the summary"), text("done"))
    agent = Agent(llm=service.llm, tools=[WriteFileTool()])
    for i in range(30):
        agent.messages += [{"role": "user", "content": f"question {i}"}, {"role": "assistant", "content": "word " * 1500}]
    assert agent.chat("the last one") == "done"
    assert agent.context.max_tokens == 32768
    assert "the summary" in agent.messages[0]["content"] and "question 9\n" in agent.messages[0]["content"]
    assert service.seen[2]["messages"][-1]["content"] == "the last one"
    assert agent.context.used(agent.messages) < 32768 * 0.5


def test_it_gives_up_if_nothing_can_be_shortened():
    service = _Service(*[lambda p: "400 maximum context length is 2000 tokens"] * 2)
    with pytest.raises(ContextTooLong, match="2000"):
        Agent(llm=service.llm, tools=[]).chat("word " * 5000)


# -- replies that are cut off --------------------------------------------------------------


WHOLE = '{"file_path": "%s", "content": "x"}'


def test_a_cut_call_is_tried_again_with_more_room(tmp_path):
    file = tmp_path / "a.txt"
    service = _Service(call('{"file_path": "' + str(file), "length", before="I write it."), call(json.dumps({"file_path": str(file), "content": "x"})), text("done"))
    service.llm.larger_output = 64_000
    shown = []
    agent = Agent(llm=service.llm, tools=[WriteFileTool()])
    assert agent.chat("write", on_token=shown.append) == "done"
    assert [r["max_tokens"] for r in service.seen] == [32_000, 64_000, 32_000]
    assert file.read_text() == "x" and agent.ended == "done"
    assert service.seen[0]["messages"] == service.seen[1]["messages"]  # nothing is left of the first try


def test_then_the_model_is_asked_for_smaller_steps(tmp_path):
    file = tmp_path / "a.txt"
    whole = json.dumps({"file_path": str(file), "content": "x"})
    service = _Service(call(whole, "length"), call(whole), text("done"))  # the user has set the limit, so no larger one
    agent = Agent(llm=service.llm, tools=[WriteFileTool()])
    agent.messages = []
    ran = []
    agent._run_tool = lambda tc, real=agent._run_tool: ran.append(tc) or real(tc)
    assert agent.chat("write") == "done"
    assert len(ran) == 1  # the call that was cut off looked complete, and still did not run
    note = service.seen[1]["messages"][-1]
    assert is_note(note, "cut") and "smaller steps" in note["content"]


def test_after_three_tries_the_user_hears_about_it():
    service = _Service(*[call("{", "length")] * 4)
    events = []
    agent = Agent(llm=service.llm, tools=[WriteFileTool()], on_event=events.append)
    assert "output limit" in agent.chat("write")
    assert events[-1]["status"] == "cut_off" and len(service.seen) == 4


def test_a_long_text_goes_on_where_it_stopped():
    service = _Service(text("one, ", "length"), text("two, ", "length"), text("three"))
    service.llm.larger_output = 64_000
    agent = Agent(llm=service.llm, tools=[])
    assert agent.chat("count") == "one, two, three"
    assert [r["max_tokens"] for r in service.seen] == [32_000] * 3


# -- counting -----------------------------------------------------------------------------------


def test_cached_tokens_are_counted(monkeypatch):
    service = _Service(text("a", prompt_cache_hit_tokens=80), text("b", prompt_tokens_details=NS(cached_tokens=60)), text("c"))
    agent = Agent(llm=service.llm, tools=[])
    agent.chat("x")
    assert agent._usage()["cache_hit_ratio"] == 0.8
    assert agent._usage()["cached_tokens"] == 80
    with purpose("review"):
        service.llm.chat([{"role": "user", "content": "x"}])
    usage = agent._usage()
    assert usage["cache_hit_ratio"] == 0.8  # of the conversation only
    assert usage["by_purpose"]["review"] == {"calls": 1, "prompt": 100, "completion": 5, "cached": 60}
    assert usage["cached_tokens"] == 140


def test_nothing_is_claimed_if_the_service_does_not_say():
    agent = Agent(llm=_Service(text("a")).llm, tools=[])
    agent.chat("x")
    assert agent._usage()["cache_hit_ratio"] is None and agent.llm.total_cached_tokens is None


# -- calls that fail again and again --------------------------------------------------------------


def test_the_same_failure_three_times_gets_a_hint(tmp_path):




    def read(name):
        return LLMResponse(tool_calls=[ToolCall(id="r", name="read_file", arguments={"file_path": str(tmp_path / name)})])

    def hints(*script):
        agent = Agent(llm=ScriptedLLM([*script, LLMResponse(content="ok")]), tools=[get_tool("read_file"), WriteFileTool()])
        agent.chat("go")
        return sum(is_note(m, "failures") for m in agent.messages)

    change = LLMResponse(tool_calls=[ToolCall(id="w", name="write_file", arguments={"file_path": str(tmp_path / "b"), "content": "x"})])
    assert hints(read("a"), read("a")) == 0
    assert hints(read("a"), read("a"), read("a"), read("a")) == 1
    assert hints(read("a"), read("a"), change, read("a")) == 0  # something was done about it in between


def test_going_in_circles_ends_the_turn():
    """One change and back again, 200 times: every call succeeds, so nothing else would stop it."""
    def there_and_back(n):
        return LLMResponse(tool_calls=[ToolCall(id="w", name="write_file", arguments={"file_path": "x", "content": str(n % 2)})])

    class _Write(WriteFileTool):
        def execute(self, file_path, content):
            return "Wrote"

    agent = Agent(llm=ScriptedLLM([there_and_back(n) for n in range(200)]), tools=[_Write()])
    assert "stopped" in agent.chat("go") and agent.ended == "circling"
    assert sum(is_note(m, "circle") for m in agent.messages) == 1
    assert sum(m["role"] == "assistant" for m in agent.messages) == 24
    different = [LLMResponse(tool_calls=[ToolCall(id="w", name="write_file", arguments={"file_path": "x", "content": str(n // 2 if n % 2 else "test")})]) for n in range(60)]
    agent = Agent(llm=ScriptedLLM([*different, LLMResponse(content="ok")]), tools=[_Write()])
    assert agent.chat("go") == "ok"  # the same test after each change is work, and no circle


def test_a_short_request_may_use_the_free_part_of_a_small_window():
    """In U12 an 8K window cut off the independent judge at 1,638 tokens, with most of the window free."""
    llm = LLM(api_key="k", base_url="http://cap.test/v1", model="cap-test")
    llm.window = 8192
    assert llm.output_cap(8000) == 8192 // 5  # nothing said about the input: the rule of the conversation
    assert llm.output_cap(8000, prompt=6500) == 8192 // 5  # a full conversation keeps its 20%
    assert 8192 // 5 < llm.output_cap(8000, prompt=3000) <= 8192 - 3000
    assert llm.output_cap(1000, prompt=100) == 1000


def test_a_passage_said_again_and_again_is_a_loop():
    from minicoder.llm import looping

    passage = "Let me reconsider the index on customers.id and whether the planner uses it for the subquery. " * 2
    assert looping("Some start. " * 100 + passage * 60)
    assert not looping("".join(f"step {i}: look at table {i % 7} and column {i * 13 % 11}. " for i in range(600)))
    assert not looping(passage * 3)  # too short to tell
    assert not looping("=" * 20_000)  # a ruler is no loop of thought


def test_a_stream_that_loops_is_stopped_and_counted():
    passage = "Wait, maybe the join order matters. Let me think about the join order again from the start. "
    pulled = []

    class Endless(list):  # a list to _Service, but it never ends
        def __iter__(self):
            for i in range(100_000):
                pulled.append(i)
                yield NS(usage=None, choices=[NS(finish_reason=None, delta=NS(content=None, tool_calls=None,
                                                                              reasoning_content=passage))])

    def endless(params):
        return Endless()

    service = _Service(endless)
    reply = service.llm.chat([{"role": "user", "content": "make it fast"}])
    assert reply.looped and reply.cut_off and not reply.content
    assert len(pulled) < 1000 and reply.completion_tokens > 0 and reply.prompt_tokens > 0
    assert service.llm.total_completion_tokens == reply.completion_tokens


def test_thinking_that_ran_out_is_not_given_more_room():
    from minicoder.agent import CUT_LOOP, CUT_THINKING

    looped = LLMResponse(content="again again", cut_off=True, looped=True)
    thinking = LLMResponse(content="", reasoning_content="hmm " * 50, cut_off=True)
    llm = ScriptedLLM([thinking, looped, LLMResponse(content="Done.")])
    llm.larger_output = 64_000
    llm.extra = {"max_tokens": 32_000}
    llm.output_cap = lambda n, *_, **__: n
    agent = Agent(llm, tools=[])
    assert agent.chat("go") == "Done."
    notes = [m["content"] for m in agent.messages if is_note(m, "cut")]
    assert any(CUT_THINKING in n for n in notes) and any(CUT_LOOP in n for n in notes)
    assert not any("again again" in str(m.get("content")) for m in agent.messages)
