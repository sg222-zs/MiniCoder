"""U6b: what the user sends while a turn runs (serve.py, Agent._deliver_messages).

Every message ends up exactly once: as the start of a turn, added to the running one,
refused, or taken back. When it joins depends on what the model is doing, see serve.py."""

import random
import threading
import time

from minicoder import Agent
from minicoder.attachments import to_api
from minicoder.background import is_notice
from minicoder.demo import ScriptedLLM
from minicoder.host.engine import events_from_messages
from minicoder.llm import LLMResponse

from .test_events import _Tool, calls
from .test_serve import serve, statuses


class Recording(ScriptedLLM):
    """Keeps what each request contained."""

    def __init__(self, script):
        super().__init__(script)
        self.seen = []

    def chat(self, messages, tools=None, on_token=None, on_reasoning=None, max_tokens=None):
        self.seen.append(list(messages))
        return super().chat(messages, tools, on_token, on_reasoning)


def said(messages):
    return [m["content"] for m in messages if m["role"] == "user" and not is_notice(m)]


def kinds(events):
    return [e["type"] for e in events]


def received(c):
    """The engine has read everything sent before: commands are read in order, and this one answers."""
    c.send("set_plan_mode", enabled=False)
    c.wait("plan_mode_changed")


def blocking_tool(name="read_file"):
    """A tool that runs until `go` is set; `started` tells that it runs."""
    started, go = threading.Event(), threading.Event()

    def action(tag):
        started.set()
        assert go.wait(10)
        return f"{tag} done"

    return _Tool(name, action), started, go


def test_a_message_sent_while_a_tool_runs_joins_the_turn_before_the_next_call():
    tool, started, go = blocking_tool()
    llm = Recording([calls("read_file"), LLMResponse(content="with a test")])

    def client(c):
        c.send("user_message", text="fix it", id="m1")
        assert started.wait(10)
        c.send("user_message", text="and add a test", id="m2")
        received(c)
        go.set()
        c.wait("turn_finished")

    agent, events = serve(None, client, [tool], llm=llm)
    assert statuses(events) == ["done"]
    started_turn = next(e for e in events if e["type"] == "turn_started")
    added = next(e for e in events if e["type"] == "message_added")
    assert started_turn["message_id"] == "m1" and added["id"] == "m2" and added["text"] == "and add a test"
    order = kinds(events)
    assert order.index("tool_finished") < order.index("message_added") < order.index("turn_finished")
    # the next request ends with it, after the tool's result; the first is its beginning, unchanged
    assert llm.seen[1][-1]["content"] == "and add a test" and llm.seen[1][-2]["role"] == "tool"
    assert llm.seen[1][:len(llm.seen[0])] == llm.seen[0]
    assert said(agent.messages) == ["fix it", "and add a test"]
    assert agent.messages[-2]["added"] is True and "added" not in agent.messages[1]


def test_while_an_approval_waits_the_message_waits_too():
    def client(c):
        c.send("user_message", text="run it", id="m1")
        request = c.wait("approval_requested")
        c.send("user_message", text="but not on main", id="m2")
        received(c)
        assert "message_added" not in kinds(c.events)  # the user decides first
        c.send("approval_response", request_id=request["request_id"], decision="once")
        c.wait("turn_finished")

    _, events = serve([calls("bash"), LLMResponse(content="ok")], client, [_Tool("bash")])
    order = kinds(events)
    assert order.index("approval_resolved") < order.index("tool_finished") < order.index("message_added")
    assert statuses(events) == ["done"]


def test_while_the_model_only_writes_its_answer_the_message_begins_the_next_turn():
    writing, go = threading.Event(), threading.Event()

    class Writing(ScriptedLLM):
        def chat(self, messages, tools=None, on_token=None, on_reasoning=None, max_tokens=None):
            if not writing.is_set():
                on_token("I am ")
                writing.set()
                assert go.wait(10)
            return super().chat(messages, tools, on_token, on_reasoning)

    def client(c):
        c.send("user_message", text="explain it", id="m1")
        assert writing.wait(10)
        c.send("user_message", text="shorter", id="m2")
        received(c)
        go.set()
        c.wait("turn_finished")
        c.wait("turn_finished")

    agent, events = serve(None, client, llm=Writing([LLMResponse(content="long"), LLMResponse(content="short")]))
    assert [e["message_id"] for e in events if e["type"] == "turn_started"] == ["m1", "m2"]
    assert "message_added" not in kinds(events)
    assert said(agent.messages) == ["explain it", "shorter"]


def test_messages_that_wait_join_one_turn_in_the_order_they_were_sent():
    tool, started, go = blocking_tool()
    llm = Recording([calls("read_file"), LLMResponse(content="ok")])

    def client(c):
        c.send("user_message", text="one", id="m1")
        assert started.wait(10)
        for i in (2, 3, 4):
            c.send("user_message", text=f"also {i}", id=f"m{i}")
        received(c)
        go.set()
        c.wait("turn_finished")

    _, events = serve(None, client, [tool], llm=llm)
    assert [e["id"] for e in events if e["type"] == "message_added"] == ["m2", "m3", "m4"]
    assert said(llm.seen[1]) == ["one", "also 2", "also 3", "also 4"]


def test_a_compaction_asked_for_before_the_message_comes_first():
    tool, started, go = blocking_tool()

    def client(c):
        c.send("user_message", text="one", id="m1")
        assert started.wait(10)
        c.send("compact")
        c.send("user_message", text="two", id="m2")
        received(c)
        go.set()
        c.wait("turn_finished")
        c.wait("turn_finished")

    _, events = serve([calls("read_file"), LLMResponse(content="1"), LLMResponse(content="2")], client, [tool])
    order = kinds(events)
    assert "message_added" not in order
    second = [i for i, e in enumerate(events) if e["type"] == "turn_started"][1]
    assert order.index("compact_finished") < second and events[second]["message_id"] == "m2"


def test_stop_keeps_what_waits_and_sends_it_at_once():
    tool, started, _go = blocking_tool()

    def client(c):
        c.send("user_message", text="one", id="m1")
        assert started.wait(10)
        c.send("user_message", text="two", id="m2")
        received(c)
        c.send("interrupt")
        c.wait("turn_finished")
        c.wait("turn_finished")

    agent, events = serve([calls("read_file"), LLMResponse(content="2")], client, [tool])
    assert statuses(events) == ["interrupted", "done"]
    assert [e["message_id"] for e in events if e["type"] == "turn_started"] == ["m1", "m2"]
    assert said(agent.messages) == ["one", "two"]


def test_send_now_stops_the_turn_for_the_messages_that_wait():
    tool, started, _go = blocking_tool()

    def client(c):
        c.send("user_message", text="one", id="m1")
        assert started.wait(10)
        c.send("send_now")  # nothing waits: the turn goes on
        c.send("user_message", text="two", id="m2")
        received(c)
        assert "turn_finished" not in kinds(c.events)
        c.send("send_now")
        c.wait("turn_finished")
        c.wait("turn_finished")

    _, events = serve([calls("read_file"), LLMResponse(content="2")], client, [tool])
    assert statuses(events) == ["interrupted", "done"]
    assert events[[e["type"] for e in events].index("turn_started", 3)]["message_id"] == "m2"


def test_a_message_that_waits_can_be_taken_back_and_one_on_its_way_cannot():
    tool, started, go = blocking_tool()

    def client(c):
        c.send("user_message", text="one", id="m1")
        assert started.wait(10)
        c.send("user_message", text="two", id="m2", attachments=[])
        c.send("withdraw_message", id="m2")
        withdrawn = c.wait("message_withdrawn")
        assert withdrawn == {**withdrawn, "id": "m2", "text": "two", "attachments": []}
        c.send("withdraw_message", id="m1")  # it began the turn
        c.send("withdraw_message", id="nobody")
        received(c)
        go.set()
        c.wait("turn_finished")

    agent, events = serve([calls("read_file"), LLMResponse(content="ok")], client, [tool])
    assert kinds(events).count("message_withdrawn") == 1 and "message_added" not in kinds(events)
    assert said(agent.messages) == ["one"]
    assert statuses(events) == ["done"]


def test_messages_at_random_moments_each_arrive_exactly_once():
    """Also those that come just as a turn ends, the moment where it is easiest to lose one."""
    count = 150
    rng = random.Random(11)

    class Endless(ScriptedLLM):
        def chat(self, *args, **kwargs):
            self._turns = self._turns or [calls("read_file"), calls("read_file", "grep"), LLMResponse(content="ok")]
            return super().chat(*args, **kwargs)

    def client(c):
        for i in range(count):
            c.send("user_message", text=f"message {i}", id=f"m{i}")
            time.sleep(rng.random() * 0.006)
            if rng.random() < 0.1:
                c.send("withdraw_message", id=f"m{i}")

    tools = [_Tool("read_file", lambda tag: time.sleep(0.001) or tag), _Tool("grep")]
    agent, events = serve(None, client, tools, llm=Endless([]))
    ends = [e.get("message_id") for e in events if e["type"] == "turn_started"]
    ends += [e["id"] for e in events if e["type"] in ("message_added", "message_withdrawn")]
    assert sorted(ends) == sorted(f"m{i}" for i in range(count))  # each once, none lost
    withdrawn = {e["id"] for e in events if e["type"] == "message_withdrawn"}
    assert said(agent.messages) == [f"message {i}" for i in range(count) if f"m{i}" not in withdrawn]
    assert "message_added" in kinds(events)  # the timing covers both ways in


# -- what is kept of it ------------------------------------------------------------------


def test_the_mark_stays_here():
    marked = [{"role": "user", "content": "a"}, {"role": "user", "content": "b", "added": True}]
    sent, _ = to_api(marked)
    assert sent == [{"role": "user", "content": "a"}, {"role": "user", "content": "b"}]
    assert marked[1]["added"] is True
    plain = [{"role": "user", "content": "a"}]
    assert to_api(plain)[0] is plain


class _Turns:
    def __init__(self):
        self.asked = []

    def describe_rewind(self, count):
        self.asked.append(("describe", count))
        return {"files": [{"path": "a.py", "add": 1, "del": 0}], "kept": [], "commands": True, "known": True}

    def rewind(self, count, files):
        self.asked.append(("rewind", count, files))
        return {"files": ["a.py"] if files and count else [], "kept": []}


def _conversation():
    return [
        {"role": "user", "content": "first"}, {"role": "assistant", "content": "1"},
        {"role": "user", "content": "second"}, {"role": "assistant", "content": "working"},
        {"role": "user", "content": "also this", "added": True}, {"role": "assistant", "content": "2"},
    ]


def test_going_back_to_an_added_message_takes_back_only_the_conversation():
    agent = Agent(llm=ScriptedLLM([]), tools=[])
    agent.turns = turns = _Turns()
    agent.messages = _conversation()
    assert agent.rewind(1, "also this", preview=True)["added"] is True
    assert agent.rewind(1, "also this", files=True) == {"files": [], "kept": []}
    assert turns.asked == [("rewind", 0, False)]  # its turn keeps its snapshot
    assert said(agent.messages) == ["first", "second"]


def test_going_back_to_a_turn_counts_its_added_messages_as_part_of_it():
    agent = Agent(llm=ScriptedLLM([]), tools=[])
    agent.turns = turns = _Turns()
    agent.messages = _conversation()
    agent.rewind(2, "second", preview=True)
    agent.rewind(2, "second", files=True)
    assert turns.asked == [("describe", 1), ("rewind", 1, True)]
    assert said(agent.messages) == ["first"]


def test_a_reopened_conversation_shows_it_inside_its_turn():
    events = events_from_messages(_conversation())
    assert [e["type"] for e in events if e["type"] in ("turn_started", "message_added", "turn_finished")] == [
        "turn_started", "turn_finished", "turn_started", "message_added", "turn_finished"]
    assert next(e for e in events if e["type"] == "message_added")["text"] == "also this"
