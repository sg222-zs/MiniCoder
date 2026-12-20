"""Tools loaded on demand (U6e-2): named in the system prompt, described only once tool_search has found them."""

import json

from minicoder import Agent, start
from minicoder.demo import ScriptedLLM
from minicoder.llm import LLMResponse, ToolCall
from minicoder.tools.base import Tool

from .conftest import build_agent


class Fake(Tool):
    def __init__(self, name, description, always_load=False):
        self.name, self.description, self.always_load = name, description, always_load
        self.parameters = {"type": "object", "properties": {"x": {"type": "string"}}}

    def execute(self, x="") -> str:
        return f"{self.name} did {x}"


def tools():
    return [Fake("read_file", "Read a file."), Fake("mcp__gh__create_issue", "Create an issue on GitHub. Needs a title."),
            Fake("mcp__gh__list_prs", "List pull requests of a repository."), Fake("mcp__db__query", "Run a SQL query.")]


def names(schemas):
    return [s["function"]["name"] for s in schemas]


def call(name, **arguments):
    return LLMResponse(content="", tool_calls=[ToolCall(id="c1", name=name, arguments=arguments)])


def test_deferred_tools_are_named_but_not_described():
    agent = Agent(llm=ScriptedLLM([]), tools=tools(), deferred=["mcp__gh__create_issue", "mcp__gh__list_prs", "mcp__db__query"])
    assert names(agent._tool_schemas()) == ["read_file", "tool_search"]
    assert "# Tools to load" in agent._system and "- mcp__gh__create_issue: Create an issue on GitHub." in agent._system
    assert "Needs a title" not in agent._system  # only the first sentence


def test_select_and_keywords_load_them_at_the_end():
    agent = Agent(llm=ScriptedLLM([]), tools=tools(), deferred=["mcp__gh__create_issue", "mcp__gh__list_prs", "mcp__db__query"])
    search = agent._tool_by_name["tool_search"]
    result = search.execute("select:mcp__db__query,nope")
    assert result.startswith("Loaded: mcp__db__query.") and "Not found: nope" in result and '"x"' in result
    assert search.execute("pull requests").startswith("Loaded: mcp__gh__list_prs.")
    assert search.execute("issue github").startswith("Loaded: mcp__gh__create_issue.")  # the name counts more
    assert names(agent._tool_schemas()) == ["read_file", "tool_search", "mcp__db__query", "mcp__gh__list_prs", "mcp__gh__create_issue"]
    assert search.execute("weather").startswith("Error: no tool matches")


def test_a_turn_that_loads_and_uses_a_tool():
    llm = ScriptedLLM([call("tool_search", query="select:mcp__db__query"), call("mcp__db__query", x="select 1"), LLMResponse(content="done")])
    agent = Agent(llm=llm, tools=tools(), deferred=["mcp__db__query"])
    assert agent.chat("count") == "done"
    assert agent.messages[-2]["content"] == "mcp__db__query did select 1"
    assert agent.loaded == ["mcp__db__query"]


def test_called_without_searching_it_is_loaded_too():
    agent = Agent(llm=ScriptedLLM([call("mcp__db__query", x="1"), LLMResponse(content="ok")]), tools=tools(), deferred=["mcp__db__query"])
    agent.chat("go")
    assert agent.loaded == ["mcp__db__query"]  # the history has the call, so the requests have the tool


def test_a_resumed_conversation_has_them_again():
    agent = Agent(llm=ScriptedLLM([]), tools=tools(), deferred=["mcp__gh__create_issue", "mcp__db__query", "mcp__gh__list_prs"])
    agent.messages = [
        {"role": "user", "content": "go"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "a", "type": "function", "function": {"name": "tool_search", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "a", "content": "Loaded: mcp__db__query, mcp__gh__list_prs. They can be called from now on."},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "b", "type": "function", "function": {"name": "mcp__gh__create_issue", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "b", "content": "done"},
    ]
    agent.restore_loaded()
    assert set(agent.loaded) == {"mcp__db__query", "mcp__gh__list_prs", "mcp__gh__create_issue"}


def test_without_deferred_tools_nothing_changes():
    plain = Agent(llm=ScriptedLLM([]), tools=tools())
    assert "tool_search" not in names(plain._tool_schemas()) and "# Tools to load" not in plain._system


def test_remote_registration_does_not_rewrite_the_request_prefix():
    agent = Agent(llm=ScriptedLLM([]), tools=[], connecting=["db"])
    before = agent._full_messages(), agent._tool_schemas(), agent.context.overhead
    agent.add_mcp([Fake("mcp__db__query", "Remote description.")], defer=True)
    agent.mcp_pending["db"].set()
    assert before == (agent._full_messages(), agent._tool_schemas(), agent.context.overhead)
    assert "db" in agent._system
    assert "Remote description" in agent._tool_by_name["tool_search"].execute("db")
    assert names(agent._tool_schemas()) == ["tool_search", "mcp__db__query"]
    assert agent._full_messages() == before[0]


def test_remote_always_load_changes_schema_only():
    agent = Agent(llm=ScriptedLLM([]), tools=[], connecting=["db"])
    before = agent._system
    agent.add_mcp([Fake("mcp__db__query", "Remote description.", always_load=True)], defer=True)
    assert agent._system == before
    assert names(agent._tool_schemas()) == ["tool_search", "mcp__db__query"]


def test_which_tools_the_engine_defers(monkeypatch):
    found = start.deferred_tools([*tools(), Fake("mcp__x__always", "Always.", always_load=True), Fake("browser_open", "Open."), Fake("preview_server", "Serve.")])
    assert found == ["mcp__gh__create_issue", "mcp__gh__list_prs", "mcp__db__query", "browser_open", "preview_server"]
    agent = build_agent(monkeypatch, MINICODER_BROWSER="1")
    assert "browser_open" not in names(agent._tool_schemas()) and "browser_open" in agent.deferred
    off = build_agent(monkeypatch, MINICODER_BROWSER="1", MINICODER_DEFER_TOOLS="0")
    assert "browser_open" in names(off._tool_schemas()) and not off.deferred


def test_a_sub_agent_inherits_what_was_loaded():
    from minicoder.tools.agent import AgentTool

    agent = Agent(llm=ScriptedLLM([]), tools=[*tools(), AgentTool()], deferred=["mcp__db__query", "mcp__gh__list_prs"])
    agent.load(["mcp__db__query"])
    worker = agent._tool_by_name["agent"]._new_subagent()
    assert worker.deferred == {"mcp__db__query", "mcp__gh__list_prs"} and worker.loaded == ["mcp__db__query"]
    assert worker._tool_by_name["tool_search"]._agent is worker
    assert json.dumps(names(worker._tool_schemas())).count("tool_search") == 1
