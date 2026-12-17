"""Goal loop (改造 D): an independent judge decides whether the agent may stop."""

import json
import sys
from typing import ClassVar

import pytest

from minicoder import Agent, Config, cli
from minicoder.demo import ScriptedLLM
from minicoder.goal import GoalController, GoalError, parse_verdict, transcript
from minicoder.llm import LLMResponse, ToolCall
from minicoder.tools.agent import AgentTool
from minicoder.tools.base import Tool
from tests.conftest import repl_with


class RecordingLLM(ScriptedLLM):
    """ScriptedLLM that also remembers what each call was given."""

    def __init__(self, script, model="scripted"):
        super().__init__(script, model)
        self.calls = []

    def chat(self, messages, tools=None, on_token=None, on_reasoning=None):
        self.calls.append({"messages": messages, "tools": tools})
        return super().chat(messages, tools, on_token, on_reasoning)


class RunTests(Tool):
    """Stands in for bash: returns a canned pytest result."""

    name = "run_tests"
    description = "run the tests"
    parameters: ClassVar[dict] = {"type": "object", "properties": {}}

    def __init__(self, outputs=("2 passed, exit code 0",)):
        self.outputs = list(outputs)

    def execute(self) -> str:
        return self.outputs.pop(0)


def say(text):
    return LLMResponse(content=text)


def judge(ok, reason="r", impossible=False):
    return LLMResponse(content=json.dumps({"ok": ok, "reason": reason, "impossible": impossible}))


def run_tests_call(call_id="t1"):
    return LLMResponse(tool_calls=[ToolCall(id=call_id, name="run_tests", arguments={})])


def make_agent(script, condition="pytest exits 0", max_blocks=5, **kwargs):
    llm = RecordingLLM(script)
    agent = Agent(llm=llm, tools=[RunTests()], **kwargs)
    agent.goal = GoalController(condition, max_blocks=max_blocks)
    return agent, llm


# --- the gate in the loop -------------------------------------------------------

def test_blocked_stop_sends_the_model_back_until_the_judge_agrees():
    agent, _ = make_agent([
        say("All fixed."),                       # wants to stop, no evidence
        judge(False, "no pytest output in the conversation"),
        run_tests_call(),                        # goes back to work
        say("pytest: 2 passed, exit code 0"),
        judge(True, "pytest output shows exit code 0"),
    ])

    assert agent.chat("fix the bug") == "pytest: 2 passed, exit code 0"

    goal = agent.goal
    assert (goal.status, goal.checks, goal.last_reason) == ("met", 2, "pytest output shows exit code 0")
    nudge = agent.messages[3]
    assert nudge["role"] == "user"
    assert "\n[goal check 1/5]" in nudge["content"]
    assert "no pytest output in the conversation" in nudge["content"]
    assert agent.messages[5]["role"] == "tool"


def test_judge_is_a_tool_free_call_on_the_agents_own_llm():
    agent, llm = make_agent([say("done"), judge(True)])
    agent.chat("go")

    worker_call, judge_call = llm.calls
    assert worker_call["tools"]  # the worker has its tools
    assert judge_call["tools"] is None  # the judge has none
    system, user = judge_call["messages"]
    assert "independent completion checker" in system["content"]
    payload = json.loads(user["content"].split("Input (JSON):\n", 1)[1].split("\n\nDecide", 1)[0])
    assert payload["completion_condition"] == "pytest exits 0"
    assert "ASSISTANT:\ndone" in payload["conversation"]
    # the worker's system prompt is not part of the evidence
    assert "You are MiniCoder" not in payload["conversation"]


def test_a_separate_judge_llm_is_used_when_given():
    agent, llm = make_agent([say("done")])
    other = RecordingLLM([judge(True)])
    agent.goal.judge_llm = other
    agent.chat("go")
    assert len(llm.calls) == 1 and len(other.calls) == 1


def test_consecutive_blocks_hand_control_back():
    agent, llm = make_agent(
        [say("done"), judge(False, "a"), say("done"), judge(False, "b"), say("done"), judge(False, "c")],
        max_blocks=2,
    )
    assert agent.chat("go") == "done"
    goal = agent.goal
    assert (goal.status, goal.blocks, goal.last_reason) == ("blocked", 3, "c")
    assert goal.active  # kept, not marked done

    # the next user turn starts the count over and checks again
    llm._turns += [say("now done"), judge(True, "ok")]
    agent.chat("keep going")
    assert goal.status == "met"


def test_impossible_stops_and_deactivates_the_goal():
    agent, llm = make_agent([say("cannot: no such file"), judge(False, "missing input", impossible=True)])
    agent.chat("go")
    assert agent.goal.status == "impossible" and not agent.goal.active

    llm._turns += [say("hi")]  # no judge turn scripted: it must not be called
    assert agent.chat("hello") == "hi"


@pytest.mark.parametrize("bad", ["sure, looks good", '{"ok": "yes", "reason": "x"}', "```json\n{oops}\n```"])
def test_unparsable_verdict_stops_with_an_error(bad):
    agent, _ = make_agent([say("done"), LLMResponse(content=bad)])
    with pytest.raises(GoalError):
        agent.chat("go")
    assert agent.goal.status == "error"
    assert agent.goal.active  # kept for the next turn
    assert agent.messages[-1]["role"] == "assistant"  # history stays well-formed


def test_failing_judge_call_stops_with_an_error():
    class Boom:
        def chat(self, **kwargs):
            raise ConnectionError("network down")

    agent, _ = make_agent([say("done")])
    agent.goal.judge_llm = Boom()
    with pytest.raises(GoalError, match="network down"):
        agent.chat("go")


def test_max_rounds_still_bounds_the_loop():
    script = []
    for _ in range(3):
        script += [say("done"), judge(False)]
    agent, _ = make_agent(script, max_blocks=50, max_rounds=3)
    assert agent.chat("go") == "(reached maximum tool-call rounds)"
    assert agent.goal.status == "active"


def test_without_a_goal_the_loop_is_unchanged():
    llm = RecordingLLM([say("hello")])
    agent = Agent(llm=llm, tools=[RunTests()])
    assert agent.chat("hi") == "hello"
    assert len(llm.calls) == 1
    assert "# Active goal" not in agent._full_messages()[0]["content"]


def test_plan_mode_skips_the_judge():
    agent, llm = make_agent([say("1. do x\n2. do y")])
    agent.plan_mode = True
    agent.chat("plan it")
    assert len(llm.calls) == 1 and agent.goal.checks == 0


def test_goal_prompt_is_injected_only_while_active():
    agent, _ = make_agent([say("done"), judge(True)])
    agent._tell_news()
    assert "# Active goal\nThe user set this completion condition:\npytest exits 0" in agent.messages[0]["content"]
    agent.chat("go")
    agent._tell_news()
    assert "no active goal" in agent.messages[-1]["content"]


def test_subagents_and_reset_drop_the_goal():
    agent, _ = make_agent([])
    agent.tools.append(AgentTool())
    agent.__init__(llm=agent.llm, tools=agent.tools)  # rewire the agent tool to its parent
    agent.goal = GoalController("x")
    child = next(t for t in agent.tools if t.name == "agent")._new_subagent()
    assert child.goal is None

    agent.reset()
    assert agent.goal is None


# --- the pieces -----------------------------------------------------------------

def test_transcript_keeps_recent_messages_and_trims_long_ones():
    messages = [{"role": "user", "content": f"old {i} " + "z" * 200} for i in range(50)]
    messages += [
        {"role": "assistant", "content": None, "tool_calls": [
            {"id": "c", "type": "function", "function": {"name": "bash", "arguments": '{"command": "pytest"}'}}]},
        {"role": "tool", "tool_call_id": "c", "content": "HEAD " + "x" * 10_000 + " TAIL exit 0"},
    ]
    text = transcript(messages, max_chars=6000, max_message_chars=2000)

    assert len(text) <= 6000
    assert "old 0 " not in text and "old 49 " in text  # oldest dropped first
    assert '[tool call bash] {"command": "pytest"}' in text
    assert "TOOL RESULT:\nHEAD" in text and "TAIL exit 0" in text  # head and tail kept
    assert "characters omitted" in text


def test_transcript_always_keeps_the_newest_message():
    text = transcript([{"role": "user", "content": "y" * 50_000}], max_chars=1000, max_message_chars=800)
    assert text.startswith("USER:\nyyy") and len(text) <= 1000


def test_parse_verdict_accepts_fences_and_surrounding_prose():
    assert parse_verdict('```json\n{"ok": true, "reason": "fine"}\n```').ok
    v = parse_verdict('Verdict: {"ok": false, "reason": "missing", "impossible": false} thanks')
    assert (v.ok, v.reason, v.impossible) == (False, "missing", False)


@pytest.mark.parametrize("bad", [
    "", "[]", '{"reason": "x"}', '{"ok": true}', '{"ok": true, "reason": " "}',
    '{"ok": false, "reason": "x", "impossible": "no"}', '{"ok": true, "reason": "x", "impossible": true}',
])
def test_parse_verdict_rejects_malformed_answers(bad):
    with pytest.raises(GoalError):
        parse_verdict(bad)


def test_goal_controller_validates_input():
    with pytest.raises(ValueError):
        GoalController("   ")
    with pytest.raises(ValueError):
        GoalController("x", max_blocks=0)


# --- config and CLI ------------------------------------------------------------

def test_config_goal_settings(monkeypatch):
    config = Config.from_env()
    assert (config.goal_max_blocks, config.judge_model) == (5, None)
    monkeypatch.setenv("MINICODER_GOAL_MAX_BLOCKS", "3")
    monkeypatch.setenv("MINICODER_JUDGE_MODEL", "deepseek-v4-pro")
    config = Config.from_env()
    assert (config.goal_max_blocks, config.judge_model) == (3, "deepseek-v4-pro")
    monkeypatch.setenv("MINICODER_GOAL_MAX_BLOCKS", "0")
    with pytest.raises(ValueError, match="MINICODER_GOAL_MAX_BLOCKS"):
        Config.from_env()


def test_new_goal_builds_a_judge_only_for_a_separate_model():
    config = Config(api_key="k", goal_max_blocks=4)
    goal = cli._new_goal("c", config)
    assert goal.judge_llm is None and goal.max_blocks == 4

    built = []
    config.judge_model = "judge-model"
    goal = cli._new_goal("c", config, lambda **kw: built.append(kw) or "judge")
    assert goal.judge_llm == "judge" and built[0]["model"] == "judge-model"


@pytest.mark.parametrize("script, code", [
    ([say("done"), judge(True)], None),
    ([say("done"), judge(False), say("done"), judge(False)], 2),
    ([say("done"), judge(False, impossible=True)], 3),
    ([say("done"), LLMResponse(content="not json")], 1),
])
def test_one_shot_exit_codes(script, code, capsys):
    agent, _ = make_agent(script, max_blocks=1)
    if code is None:
        cli._run_once(agent, "go")
    else:
        with pytest.raises(SystemExit) as exc:
            cli._run_once(agent, "go")
        assert exc.value.code == code
    err = capsys.readouterr().err
    if code in (None, 2, 3):
        assert "Goal" in err


def test_cli_goal_flag_sets_the_goal(monkeypatch):
    monkeypatch.setenv("MINICODER_API_KEY", "test-key")
    monkeypatch.setattr(sys, "argv", ["minicoder", "-p", "fix it", "--goal", "pytest exits 0"])
    monkeypatch.setattr(cli, "load_mcp_tools", list)
    captured = {}
    monkeypatch.setattr(cli, "_run_once", lambda agent, prompt: captured.setdefault("agent", agent))
    cli.main()
    goal = captured["agent"].goal
    assert goal.condition == "pytest exits 0" and goal.judge_llm is None


def test_repl_goal_commands(monkeypatch, capsys):
    llm = RecordingLLM([say("working... done"), judge(True, "verified")])
    agent = Agent(llm=llm, tools=[RunTests()])

    repl_with(monkeypatch, agent, ["/goal", "/goal pytest exits 0", "/goal", "/goal clear", "/goal", "quit"])

    out = capsys.readouterr()
    assert out.out.count("No goal set") == 2
    assert "Goal set: pytest exits 0" in out.out
    assert "Goal (met): pytest exits 0" in out.out
    assert "Goal cleared." in out.out
    assert "Goal met: verified" in out.err
    # setting the goal started the work right away
    assert llm.calls[0]["messages"][-2]["content"] == "Work toward this goal until it is met: pytest exits 0"
    assert agent.goal is None


def test_on_verdict_sees_every_judgement():
    seen = []
    agent, _ = make_agent([say("done"), judge(False, "a"), say("done"), judge(True, "b")])
    agent.goal.on_verdict = lambda goal, verdict: seen.append((goal.status, goal.blocks, verdict.reason))
    agent.chat("go")
    assert seen == [("active", 1, "a"), ("met", 1, "b")]


def test_cli_prints_blocked_checks(capsys):
    agent, _ = make_agent([say("done"), judge(False, "no test output"), say("done"), judge(True)])
    agent.goal = cli._new_goal("pytest exits 0", Config(api_key="k"))
    cli._run_once(agent, "go")
    assert "[goal check 1/5] not met: no test output" in capsys.readouterr().err
