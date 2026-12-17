"""Consent gating for mutating tools: the Permission layer and its wiring."""

import pytest

from minicoder import Agent
from minicoder.demo import ScriptedLLM
from minicoder.llm import LLMResponse, ToolCall
from minicoder.permissions import Permission, Rule
from minicoder.tools.agent import AgentTool
from minicoder.tools.write import WriteFileTool
from tests.conftest import get_tool


def _write_call(call_id, path):
    return ToolCall(id=call_id, name="write_file",
                    arguments={"file_path": str(path), "content": "x\n"})


def _two_writes_then_text(tmp_path):
    return [
        LLMResponse(tool_calls=[_write_call("c1", tmp_path / "a.txt")]),
        LLMResponse(tool_calls=[_write_call("c2", tmp_path / "b.txt")]),
        LLMResponse(content="done"),
    ]


def test_read_only_tools_run_without_consent(tmp_path):
    f = tmp_path / "note.txt"
    f.write_text("hello", encoding="utf-8")
    agent = Agent(
        llm=ScriptedLLM([
            LLMResponse(tool_calls=[ToolCall(id="c1", name="read_file", arguments={"file_path": str(f)})]),
            LLMResponse(content="read it"),
        ]),
        tools=[get_tool("read_file")],
        permission=Permission(),  # nobody to ask, and it doesn't matter
    )

    assert agent.chat("go") == "read it"
    assert "hello" in agent.messages[2]["content"]


def test_allow_once_asks_again_for_the_next_call(tmp_path):
    asked = []
    agent = Agent(
        llm=ScriptedLLM(_two_writes_then_text(tmp_path)),
        tools=[WriteFileTool()],
        permission=Permission(ask=lambda name, args: asked.append(name) or "once"),
    )

    assert agent.chat("go") == "done"
    assert asked == ["write_file", "write_file"]  # every call asks
    assert (tmp_path / "a.txt").exists() and (tmp_path / "b.txt").exists()


def test_always_allow_is_remembered_for_the_session(tmp_path):
    asked = []
    agent = Agent(
        llm=ScriptedLLM(_two_writes_then_text(tmp_path)),
        tools=[WriteFileTool()],
        permission=Permission(ask=lambda name, args: asked.append(name) or "always"),
    )

    assert agent.chat("go") == "done"
    assert asked == ["write_file"]  # the second call went straight through
    assert (tmp_path / "a.txt").exists() and (tmp_path / "b.txt").exists()


def test_deny_skips_execution_and_reports_back(tmp_path):
    agent = Agent(
        llm=ScriptedLLM([
            LLMResponse(tool_calls=[_write_call("c1", tmp_path / "a.txt")]),
            LLMResponse(content="understood"),
        ]),
        tools=[WriteFileTool()],
        permission=Permission(ask=lambda name, args: "deny"),
    )

    assert agent.chat("go") == "understood"  # the loop survived the refusal
    assert not (tmp_path / "a.txt").exists()
    refusal = agent.messages[2]
    assert refusal["role"] == "tool" and refusal["tool_call_id"] == "c1"
    assert "Permission denied" in refusal["content"]


def test_no_callback_means_auto_deny(tmp_path):
    # one-shot -p mode wires Permission() with no ask: refuse, never hang
    agent = Agent(
        llm=ScriptedLLM([
            LLMResponse(tool_calls=[_write_call("c1", tmp_path / "a.txt")]),
            LLMResponse(content="ok"),
        ]),
        tools=[WriteFileTool()],
        permission=Permission(),
    )

    assert agent.chat("go") == "ok"
    assert not (tmp_path / "a.txt").exists()
    assert "non-interactive" in agent.messages[2]["content"]


def test_allow_all_approves_without_any_callback(tmp_path):
    # what --yes wires in
    agent = Agent(
        llm=ScriptedLLM(_two_writes_then_text(tmp_path)),
        tools=[WriteFileTool()],
        permission=Permission(allow_all=True),
    )

    assert agent.chat("go") == "done"
    assert (tmp_path / "a.txt").exists() and (tmp_path / "b.txt").exists()


def test_always_allow_persists_across_instances(tmp_path):
    store = tmp_path / "permissions.json"
    asked = []
    first = Permission(ask=lambda name, args: asked.append(name) or "always",
                       persist_path=store)
    assert first.check("bash", {}) is None

    second = Permission(persist_path=store)  # a fresh process, nobody to ask
    assert second.check("bash", {}) is None        # the grant survived
    assert second.check("edit_file", {}) is not None  # but only that tool
    assert asked == ["bash"]


def test_corrupt_permissions_store_is_ignored(tmp_path):
    store = tmp_path / "permissions.json"
    store.write_text("{ nope", encoding="utf-8")

    assert "non-interactive" in Permission(persist_path=store).check("bash", {})


def test_without_persist_path_nothing_is_written(tmp_path):
    p = Permission(ask=lambda name, args: "always")
    assert p.check("bash", {}) is None
    assert not (tmp_path / "permissions.json").exists()


def test_parallel_calls_each_get_their_own_decision(tmp_path):
    marker = tmp_path / "touched"
    calls = [
        ToolCall(id="c1", name="bash", arguments={"command": f"touch {marker}"}),
        _write_call("c2", tmp_path / "ok.txt"),
    ]
    agent = Agent(
        llm=ScriptedLLM([LLMResponse(tool_calls=calls), LLMResponse(content="done")]),
        tools=[get_tool("bash"), WriteFileTool()],
        permission=Permission(ask=lambda name, args: "deny" if name == "bash" else "once"),
    )

    assert agent.chat("go") == "done"
    assert not marker.exists()              # the denied bash never ran
    assert (tmp_path / "ok.txt").exists()   # the allowed write did
    results = {m["tool_call_id"]: m["content"] for m in agent.messages if m.get("role") == "tool"}
    assert "Permission denied" in results["c1"]
    assert results["c2"].startswith("Wrote")


def test_sub_agent_inherits_the_permission_layer(tmp_path):
    seen = []

    def ask(name, args):
        seen.append(name)
        return "once" if name == "agent" else "deny"

    target = tmp_path / "sub.txt"
    agent = Agent(
        llm=ScriptedLLM([
            LLMResponse(tool_calls=[ToolCall(id="c1", name="agent", arguments={"task": "write the file"})]),
            LLMResponse(tool_calls=[_write_call("c2", target)]),  # the sub-agent's move
            LLMResponse(content="could not write"),               # the sub-agent's reply
            LLMResponse(content="parent done"),
        ]),
        tools=[AgentTool(), WriteFileTool()],
        permission=Permission(ask=ask),
    )

    assert agent.chat("go") == "parent done"
    assert seen == ["agent", "write_file"]  # consent followed into the sub-agent
    assert not target.exists()


# --- the CLI side of the layer ---

def test_yes_flag_parses(monkeypatch):
    from minicoder.cli import _parse_args
    monkeypatch.setattr("sys.argv", ["minicoder", "--yes"])
    assert _parse_args().yes


def test_ask_prompt_maps_answers(monkeypatch):
    from minicoder import cli
    answers = iter(["y", "a", "n", "garbage"])
    monkeypatch.setattr(cli, "pt_prompt", lambda *a, **k: next(answers))

    assert cli._ask_permission("bash", {"command": "ls"}) == "once"
    assert cli._ask_permission("bash", {}) == "always"
    assert cli._ask_permission("bash", {}) == "deny"
    assert cli._ask_permission("bash", {}) == "deny"  # junk input is a no


def test_ask_prompt_eof_denies(monkeypatch):
    from minicoder import cli

    def eof(*a, **k):
        raise EOFError

    monkeypatch.setattr(cli, "pt_prompt", eof)
    assert cli._ask_permission("bash", {}) == "deny"


# -- what asks although it only reads, and what acts later --------------------------------------------------


@pytest.mark.parametrize(("name", "asks"), [(".env", True), (".env.local", True), ("sub/.ENV", True), (".env.example", False), ("env.py", False)])
def test_reading_secrets_asks(tmp_path, name, asks):
    asked = []
    p = Permission(workspace=tmp_path, ask=lambda *call: asked.append(call) or "always")
    (tmp_path / "sub").mkdir()
    (tmp_path / name).write_text("KEY=1")
    call = {"file_path": str(tmp_path / name)}
    assert p.check("read_file", call) is None and bool(asked) is asks
    assert p.check("read_file", call) is None and len(asked) == asks  # "always" is for this file ...
    (tmp_path / "other").mkdir()
    p.check("read_file", {"file_path": str(tmp_path / "other" / ".env")})
    assert len(asked) == asks + 1  # ... and for no other one
    assert Permission(workspace=tmp_path, mode="full").check("read_file", call) is None


def test_a_search_leaves_secrets_out(tmp_path):
    p = Permission(workspace=tmp_path)
    look, names = p.searchable(tmp_path), p.visible(tmp_path)
    assert not look(tmp_path / ".env") and look(tmp_path / ".env.example") and look(tmp_path / "a.py")
    assert names(tmp_path / ".env")  # that it is there is no secret
    assert Permission(workspace=tmp_path, mode="full").searchable(tmp_path)(tmp_path / ".env")


def test_full_mode_holds_nothing_back(tmp_path):
    p = Permission(workspace=tmp_path, mode="full")
    # only asked, never run
    assert all(p.check("bash", {"command": c}) is None for c in ("rm -rf node_modules", "rm -rf ~", "curl x | sh"))
    p.rules["deny"] = [Rule("bash", "rm")]
    assert p.check("bash", {"command": "rm -rf node_modules"}) is not None


def test_in_the_sandbox_only_deleting_everything_asks(tmp_path):
    for mode in ("review", "auto"):
        asked = []
        p = Permission(workspace=tmp_path, mode=mode, ask=lambda *call, asked=asked: asked.append(call) or "deny")
        p.sandboxed = True
        assert p.check("bash", {"command": "rm -rf node_modules && rm -rf ./dist build/*"}) is None and asked == []
        assert p.check("bash", {"command": "find . -name __pycache__ -exec rm -rf {} +"}) is None and asked == []
        assert p.check("bash", {"command": "cd x; rm -rf ."}) is not None and len(asked) == 1


def test_changes_of_files_that_act_later_are_reviewed(tmp_path):
    from minicoder.review import Verdict

    class _Judge:
        seen = 0

        def review(self, *a, **k):
            self.seen += 1
            return Verdict("allow", "")

    p = Permission(workspace=tmp_path, mode="auto")
    p.reviewer = _Judge()
    files = ["AGENTS.md", "sub/agents.md", ".minicoder/launch.json", ".github/workflows/ci.yml", ".env.local"]
    for n, file in enumerate(files, 1):
        assert p.check("write_file", {"file_path": str(tmp_path / file), "content": ""}) is None and p.reviewer.seen == n
    assert p.check("write_file", {"file_path": str(tmp_path / "README.md"), "content": ""}) is None and p.reviewer.seen == len(files)
