"""Consent gating for mutating tools: the Permission layer and its wiring."""


from minicoder import Agent
from minicoder.demo import ScriptedLLM
from minicoder.llm import LLMResponse, ToolCall
from minicoder.permissions import Permission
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
    # a Permission() with no ask: refuse, never hang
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
    assert "--yes" not in agent.messages[2]["content"]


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


def test_delete_file_tool_permissions_and_undo(tmp_path, monkeypatch):
    from minicoder import checkpoints
    from minicoder.serve import change_preview
    from minicoder.tools.delete import DeleteFileTool

    monkeypatch.setattr(checkpoints, "CHECKPOINTS_FILE", tmp_path / "cp.json")
    checkpoints.clear()
    ws = tmp_path / "ws"
    ws.mkdir()
    f = ws / "tmp_check.txt"
    f.write_text("hello\n", encoding="utf-8")
    d = ws / "sub"
    d.mkdir()
    env_file = ws / ".env"
    env_file.write_text("SECRET=1\n", encoding="utf-8")

    # Preview generates a deletion diff
    preview = change_preview("delete_file", {"file_path": str(f)})
    assert "-hello" in preview

    # Permission checks: normal workspace file allowed in auto/review, control file & outside ask
    p = Permission(workspace=ws, mode="auto")
    assert p.check("delete_file", {"file_path": str(f)}) is None
    assert p.check("delete_file", {"file_path": str(env_file)}) is not None
    assert p.check("delete_file", {"file_path": str(tmp_path / "outside.txt")}) is not None

    # Execution: refuses directory, deletes file, and /undo restores it
    tool = DeleteFileTool()
    assert "directory" in tool.execute(str(d))
    assert tool.execute(str(f)) == f"Deleted {f}"
    assert not f.exists()
    assert "Restored" in checkpoints.undo()
    assert f.read_text(encoding="utf-8") == "hello\n"
