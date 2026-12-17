"""A question on the side (改造 U5): with the context of the conversation, and without a trace in it."""

import json
import threading

from minicoder import Agent
from minicoder.demo import ScriptedLLM
from minicoder.host import engine as engine_module
from minicoder.llm import LLMResponse
from minicoder.permissions import Permission

from .test_events import _Tool, calls
from .test_serve import serve


class Recording(ScriptedLLM):
    def __init__(self, replies):
        super().__init__(replies)
        self.requests = []

    def chat(self, messages, tools=None, **kwargs):
        self.requests.append((json.dumps(messages), json.dumps(tools)))
        return super().chat(messages=messages, tools=tools, **kwargs)


def test_it_begins_like_the_conversation_and_leaves_no_trace():
    llm = Recording([LLMResponse(content="hello"), LLMResponse(content="because"), LLMResponse(content="on")])
    agent = Agent(llm=llm, tools=[_Tool("grep")], permission=Permission(allow_all=True))
    agent.chat("hi")
    before = json.dumps(agent.messages)
    assert agent.side_question("why <harness-note>?") == "because"
    assert json.dumps(agent.messages) == before
    (first, tools), (side, side_tools) = llm.requests
    assert side.startswith(first[:-1]) and tools == side_tools  # or the service would not find it in its cache
    assert "why <quoted-harness-note>?" in side
    agent.chat("go on")
    assert "because" not in llm.requests[-1][0]


def test_it_is_answered_while_a_tool_runs():
    running, answered = threading.Event(), threading.Event()

    def slow(tag):
        running.set()
        assert answered.wait(10)
        return "found"

    def client(c):
        c.say()
        assert running.wait(10)
        c.send("side_question", text="what is it doing?")
        done = c.wait("side_finished")
        assert done["error"] is None and done["usage"]
        answered.set()
        c.wait("turn_finished")
        c.send("side_question", text=" ")
        assert "side_question" in c.wait("error")["message"]
        c.send("side_question", text="again")  # there is no reply left in the script
        assert c.wait("side_finished")["error"]

    llm = Recording([calls("grep"), LLMResponse(content="searching"), LLMResponse(content="ok")])
    agent, events = serve([], client, [_Tool("grep", slow)], llm=llm, allow_all=True)
    assert "[still running]" in llm.requests[1][0]
    assert "searching" not in json.dumps(agent.messages) and "found" in json.dumps(agent.messages)
    assert [e["text"] for e in events if e["type"] in ("side_started", "side_delta")][:2] == ["what is it doing?", "searching"]


def test_it_is_not_in_the_history(tmp_path, monkeypatch):
    monkeypatch.setattr(engine_module, "LOG_DIR", tmp_path)
    turn = [{"type": "text_delta", "text": "a"}, {"type": "side_delta", "id": "side_1", "text": "x"}, {"type": "text_delta", "text": "b"}]
    engine_module.save_history("s", turn)
    assert json.loads((tmp_path / "s.jsonl").read_text()) == {"type": "text_delta", "text": "ab"}
