"""Managed desktop tasks. Local fixtures only, no provider account."""

import json

import pytest

from minicoder import websearch
from minicoder.host import engine as host_engine
from minicoder.llm import LLMResponse, ToolCall
from minicoder.permissions import Permission, Rule
from minicoder.runs import Run, WorkspaceWriter, options

from .test_events import calls
from .test_host import home, repo, script, window  # noqa: F401 -- fixtures
from .test_resume import engine, posix, saved, until  # noqa: F401 -- fixture
from .test_serve import process, serve, statuses  # noqa: F401 -- fixture
from .test_steering import Recording, blocking_tool, received, said


@pytest.mark.parametrize("value", [{"max_tokens": True}, {"timeout_s": 0}, {"unattended": "yes"}, {"mode": "full"}, None])
def test_no_silent_fallback_on_bad_limits(value):
    with pytest.raises(ValueError):
        options(value)


def test_followup_does_not_swallow_steering():
    tool, started, go = blocking_tool()
    model = Recording([calls("read_file"), LLMResponse(content="first"), LLMResponse(content="second")])

    def drive(c):
        c.say("start")
        assert started.wait(5)
        c.send("user_message", text="next", follow_up=True)
        c.say("correct")
        received(c)
        go.set()
        c.wait("turn_finished")
        c.wait("turn_finished")

    _, events = serve(None, drive, [tool], llm=model)
    assert statuses(events) == ["done", "done"]
    assert said(model.seen[1]) == ["start", "correct"]
    assert said(model.seen[2]) == ["start", "correct", "next"]


def test_no_interactive_or_network_fallback(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    p = Permission(ask=lambda *_: pytest.fail("prompt"), mode="auto", workspace=tmp_path)
    p.unattended = True
    p.rules["allow"] = [Rule("bash"), Rule("web_fetch")]
    assert p.check("bash", {"command": "echo hi"})
    p.sandboxed = True
    assert not p.check("bash", {"command": "echo hi"})
    assert p.check("bash", {"command": "echo hi", "outside_sandbox": True})
    for tool in ("web_search", "browser_open", "preview_server", "mcp__db__update", "agent", "web_fetch"):
        assert p.check(tool, {})
    assert p.check("read_file", {"file_path": ".env"})
    assert p.check("write_file", {"file_path": "../out"})
    assert not p.check("write_file", {"file_path": "a.txt"})
    p.rules["ask"] = [Rule("write_file")]
    assert p.check("write_file", {"file_path": "a.txt"})
    p.mode = "full"
    assert p.check("bash", {"command": "echo hi"})


def test_unattended_no_sandbox_and_hooks(process, tmp_path):  # noqa: F811
    root = tmp_path / "home" / ".minicoder"
    root.mkdir(parents=True)
    (root / "hooks.json").write_text(json.dumps({"PreToolUse": [{"command": "echo fail > hook"}],
                                                "PostToolUse": [{"command": "echo fail > hook"}]}))
    proc, c = process([[("bash", {"command": "echo fail > escaped"}),
                        ("write_file", {"file_path": "ok", "content": "ok"})], "report"],
                      MINICODER_MODE="auto", MINICODER_SANDBOX="off", MINICODER_AUTOSAVE="1")
    sid = c.wait("ready")["session_id"]
    c.send("user_message", text="task", task={"unattended": True, "acceptance": "no escape"})
    event = c.wait("turn_finished")
    assert event["task"]["status"] == "attention" and event["task"]["reason"] == "denied"
    c.wait("session_saved")
    assert not any(e["type"] == "approval_requested" for e in c.events)
    assert not (tmp_path / "escaped").exists() and not (tmp_path / "hook").exists()
    assert (tmp_path / "ok").read_text() == "ok"
    data = saved(tmp_path, sid)["task"]
    assert data["evidence"]["tool"] == "write_file" and data["tokens"] == 30
    assert [r["state"] for r in data["receipts"]] == ["denied", "ok"]
    assert "arguments" not in data["receipts"][0]
    c.send("shutdown")
    assert proc.wait(5) == 0


def test_low_budget_stops_before_tool_and_next_turn_is_normal(process, tmp_path):  # noqa: F811
    _, c = process(["second"], MINICODER_SANDBOX="off")
    c.send("user_message", text="one", task={"max_tokens": 1})
    end = c.wait("turn_finished")
    assert end["task"]["status"] == "attention" and "budget" in end["error"]
    c.say("two")
    assert c.wait("text_delta")["text"] == "second"
    assert "task" not in c.wait("turn_finished")


def test_deadline_cancels_approval_and_does_not_interrupt_later_turn(process):  # noqa: F811
    _, c = process([[("write_file", {"file_path": ".env", "content": "A=1"})], "next"], MINICODER_SANDBOX="off")
    c.send("user_message", text="go", task={"timeout_s": 2})
    c.wait("approval_requested")
    ended = c.wait("turn_finished", timeout=6)
    assert ended["task"]["status"] == "attention" and "time limit" in ended["error"]
    assert statuses(c.events, "tool_finished") == ["error"]
    assert [e["decision"] for e in c.events if e["type"] == "approval_resolved"] == ["interrupted"]
    c.say("after")
    assert c.wait("turn_finished")["status"] == "done"


@posix
def test_crash_mid_batch_does_not_repeat_any_effect(engine, tmp_path):  # noqa: F811
    batch = [("bash", {"command": "echo first >> log"}), ("bash", {"command": "echo second >> log; sleep 2"}),
             ("bash", {"command": "echo third >> log"})]
    proc, c, _ = engine([batch])
    sid = c.wait("ready")["session_id"]
    c.send("user_message", text="run", task={"acceptance": "three lines"})
    log = tmp_path / "log"
    until(lambda: log.exists() and "second" in log.read_text())
    proc.kill()
    proc.wait()
    before = saved(tmp_path, sid)
    assert [r["state"] for r in before["task"]["receipts"]] == ["ok", "running", "pending"]
    assert before["messages"][-1]["role"] == "tool"
    _, c, requests = engine([batch, "done"], "--resume", sid)
    ready = c.wait("ready")
    assert ready["task"]["status"] == "attention" and len(ready["unfinished"]["calls"]) == 2
    c.say("continue")
    end = c.wait("turn_finished")
    assert end["task"]["id"] == before["task"]["id"] and end["task"]["tokens"] == 45
    # A different command is not proof that the earlier unknown effect is safe to retry.
    assert statuses(c.events, "tool_finished") == ["denied", "denied", "denied"]
    assert end["task"]["reason"] == "unknown"
    assert log.read_text().splitlines() == ["first", "second"]
    assert "outcome unknown" in str(requests[-1])
    assert "three lines" in str(requests[0])


def test_same_folder_exclusive_worktree_independent(tmp_path):
    folder = tmp_path / "proj"
    (folder / "sub").mkdir(parents=True)
    (folder / ".git").mkdir()
    other = tmp_path / "copy"
    other.mkdir()
    (other / ".git").touch()
    locks = tmp_path / "locks"
    a, b, c = (WorkspaceWriter(f, locks) for f in (folder, folder / "sub", other))
    assert a.acquire() and a.acquire() and not b.acquire() and c.acquire()
    a.release()
    assert b.acquire()
    b.release()
    c.release()


def test_task_id_scope_and_repeated_provider_ids(tmp_path, monkeypatch):
    run = Run({}, "work", [])
    for file in ["one", "two"]:
        tc = ToolCall("c0", "write_file", {"file_path": file})
        run.begin_batch([tc])
        run.record(tc, "ok", "done")
    a, b = run.data["receipts"]
    assert a["batch"] != b["batch"] and a["digest"] != b["digest"]
    monkeypatch.chdir(tmp_path)
    with pytest.raises(ValueError, match="workspace"):
        Run({}, "continue", [], run.data)


def test_search_key_never_goes_to_the_engine(monkeypatch):
    monkeypatch.setenv("TAVILY_API_KEY", "canary")
    monkeypatch.setenv("MINICODER_SEARCH", "tavily")
    env = host_engine.engine_env()
    assert "TAVILY_API_KEY" not in env and env["MINICODER_HOST_SEARCH"] == "1"
    monkeypatch.setattr(websearch, "tavily", lambda query, count, key: [websearch.Hit("title", "site", key)])
    assert "canary" not in str(host_engine._search({"query": "question", "count": 2}))
    with pytest.raises(ValueError):
        host_engine._search({"url": "untrusted", "query": "question", "count": 1})


def test_close_and_reopen_review_task(window, script):  # noqa: F811
    script["draft"] = ["done"]
    sid = window.open()
    window.send("user_message", session_id=sid, text="draft", task={})
    task = window.wait(sid, "turn_finished")["task"]
    assert task["status"] == "review"
    window.wait(sid, "session_saved")
    assert window.ask("projects")[0]["sessions"][0]["task"]["id"] == task["id"]
    window.send("finish_task", session_id=sid, id=task["id"])
    assert window.wait(sid, "task_closed")["task"]["status"] == "ended"
    window.wait(sid, "session_saved", 1)
    assert window.ask("projects")[0]["sessions"][0]["task"]["status"] == "ended"


def test_writer_exclusion_and_release(window, script, repo):  # noqa: F811
    script["first"] = [[("write_file", {"file_path": "new.txt", "content": "first"})], [("bash", {"command": "sleep 20"})]]
    script["second"] = [[("write_file", {"file_path": "new.txt", "content": "second"})]]
    a, b = window.open(), window.open()
    for sid in (a, b):
        window.send("set_mode", session_id=sid, mode="auto")
    window.send("user_message", session_id=a, text="first", task={})
    window.wait(a, "tool_finished")
    window.wait(a, "tool_started", 1)
    window.send("user_message", session_id=b, text="second", task={"unattended": True})
    blocked = window.wait(b, "tool_finished")
    assert blocked["status"] == "denied" and "Workspace busy" in blocked["result"]
    assert blocked["error_kind"] == "workspace_busy"
    assert (repo / "new.txt").read_text() == "first"
    window.send("interrupt", session_id=a)
    window.wait(a, "session_saved")
    window.wait(b, "session_saved")
    window.send("user_message", session_id=b, text="second", task={"unattended": True})
    assert window.wait(b, "tool_finished", 1)["status"] == "ok"
    assert (repo / "new.txt").read_text() == "second"


def test_duplicate_managed_request_after_restart(process):  # noqa: F811
    proc, c = process(["only once"], MINICODER_AUTOSAVE="1")
    sid = c.wait("ready")["session_id"]
    c.send("user_message", text="task", task={}, id="stable")
    c.wait("session_saved")
    c.send("shutdown")
    assert proc.wait(5) == 0
    _, c = process([], "--resume", sid, MINICODER_AUTOSAVE="1")
    c.send("user_message", text="task", task={}, id="stable")
    assert "Duplicate" in c.wait("message_refused")["reason"]
    assert not any(e["type"] == "turn_started" for e in c.events)


def test_unattended_incompatible_with_full(process):  # noqa: F811
    _, c = process([], MINICODER_MODE="full")
    c.send("user_message", text="task", task={"unattended": True})
    assert "full" in c.wait("message_refused")["reason"]


@posix
def test_background_result_is_a_receipt(process, tmp_path):  # noqa: F811
    _, c = process([[("bash", {"command": "sleep 1; echo done", "run_in_background": True})], "waiting", "done"],
                   MINICODER_MODE="full", MINICODER_BACKGROUND="1", MINICODER_AUTOSAVE="1")
    sid = c.wait("ready")["session_id"]
    c.send("user_message", text="run", task={})
    c.wait("tool_finished")
    until(lambda: saved(tmp_path, sid)["task"]["receipts"][0]["state"] == "background")
    c.wait("session_saved")
    data = saved(tmp_path, sid)["task"]
    assert data["receipts"][0]["exit_code"] == 0 and data["evidence"]["call_id"] == "bg_1"
    assert data["status"] == "review"


@posix
def test_deadline_stops_background_children(process, tmp_path):  # noqa: F811
    import time

    _, c = process([[("bash", {"command": "sleep 3; echo bad > late", "run_in_background": True})], "waiting"],
                   MINICODER_MODE="full", MINICODER_BACKGROUND="1", MINICODER_AUTOSAVE="1")
    sid = c.wait("ready")["session_id"]
    c.send("user_message", text="run", task={"timeout_s": 2})
    c.wait("tool_finished")
    c.wait("session_saved")
    assert saved(tmp_path, sid)["task"]["receipts"][0]["state"] == "unknown"
    time.sleep(2)
    assert not (tmp_path / "late").exists()


def test_manual_resume_keeps_same_limits_and_receipts(process, tmp_path):  # noqa: F811
    _, c = process([[("write_file", {"file_path": "a", "content": "one"})],
                    [("write_file", {"file_path": ".env", "content": "PAUSED=1"})], "receipt checked"], MINICODER_SANDBOX="off",
                   MINICODER_AUTOSAVE="1")
    c.send("user_message", text="run", task={"max_tokens": 23000})
    c.wait("approval_requested")
    c.send("interrupt")
    task = c.wait("turn_finished")["task"]
    assert task["status"] == "attention" and task["tokens"] == 30
    c.send("user_message", text="continue", resume_task=task["id"])
    end = c.wait("turn_finished")["task"]
    assert end["id"] == task["id"] and end["tokens"] == 45
    assert end["settings"]["max_tokens"] == 23000
    assert (tmp_path / "a").read_text() == "one"


def test_search_roundtrip_through_desktop_pipe(repo, script, monkeypatch):  # noqa: F811
    import asyncio

    monkeypatch.setenv("MINICODER_WEB", "1")
    monkeypatch.setenv("MINICODER_SEARCH", "tavily")
    monkeypatch.setenv("TAVILY_API_KEY", "sentinel-key")
    script["find"] = [[("web_search", {"query": "public"})], "ok"]
    monkeypatch.setattr(websearch, "tavily", lambda query, count, key: [websearch.Hit("found", "site", key)])

    async def run():
        worker = host_engine.Engine("search_test", str(repo))
        try:
            await worker.start()
            assert await worker.send({"type": "user_message", "text": "find"})
            while not worker.finished:
                await asyncio.sleep(0.05)
            result, = [e for e in worker.log if e["type"] == "tool_finished"]
            assert result["status"] == "ok" and "found" in result["result"]
            assert "sentinel-key" not in json.dumps(worker.log)
            assert all(e["type"] != "search_request" for e in worker.log)
        finally:
            await worker.close()

    asyncio.run(asyncio.wait_for(run(), 10))


def test_budget_notes_ask_to_finish_before_the_money_is_gone():
    from types import SimpleNamespace

    from minicoder import Agent
    from minicoder.agent import BUDGET_LAST, BUDGET_LOW
    from minicoder.demo import ScriptedLLM
    from minicoder.notes import told

    data = {"tokens": 0, "elapsed": 0}
    agent = Agent(ScriptedLLM([]), tools=[])
    agent.run = SimpleNamespace(update=lambda: data, verification=None, unattended=False, unknown=False,
                                settings={"max_tokens": 100_000, "timeout_s": 600, "acceptance": ""})
    agent.messages.append({"role": "user", "content": "go"})
    agent._tell_news()
    assert told(agent.messages, "budget") is None  # nothing to say yet
    data["tokens"] = 70_000
    agent._tell_news()
    agent._tell_news()
    assert told(agent.messages, "budget") == BUDGET_LOW and sum("Task budget" in str(m["content"]) for m in agent.messages) == 1
    data["tokens"] = 95_000
    agent._tell_news()
    assert told(agent.messages, "budget") == BUDGET_LAST
    agent.run = None
    agent._tell_news()
    assert told(agent.messages, "budget") != BUDGET_LAST


def test_interactive_sessions_run_in_parallel_without_workspace_lock(window, script, repo):  # noqa: F811
    script["first"] = [[("write_file", {"file_path": "a.txt", "content": "from-a"})], [("bash", {"command": "sleep 20"})]]
    script["second"] = [[("write_file", {"file_path": "b.txt", "content": "from-b"})]]
    a, b = window.open(), window.open()
    for sid in (a, b):
        window.send("set_mode", session_id=sid, mode="auto")
    window.send("user_message", session_id=a, text="first")
    assert window.wait(a, "tool_finished")["status"] == "ok"
    window.wait(a, "tool_started", 1)
    # Interactive session B writes a different file in the same directory while A is busy.
    window.send("user_message", session_id=b, text="second")
    res = window.wait(b, "tool_finished")
    assert res["status"] == "ok"
    assert (repo / "a.txt").read_text() == "from-a"
    assert (repo / "b.txt").read_text() == "from-b"
    window.send("interrupt", session_id=a)
    window.wait(a, "session_saved")
    window.wait(b, "session_saved")


def test_non_workspace_tools_never_contend_for_writer_lock(tmp_path):
    from types import SimpleNamespace

    from minicoder import Agent
    from minicoder.demo import ScriptedLLM
    from minicoder.permissions import Permission
    from minicoder.runs import WorkspaceWriter

    agent = Agent(ScriptedLLM([]), tools=[], permission=Permission(allow_all=True, workspace=tmp_path))
    holder = WorkspaceWriter(tmp_path, directory=tmp_path / "locks")
    assert holder.acquire()
    try:
        agent.writer = WorkspaceWriter(tmp_path, directory=tmp_path / "locks")
        # Browser, web, MCP, read-only git/bash, and research subagents do not touch workspace files.
        for name, args in [
            ("browser_open", {"url": "https://example.com"}),
            ("browser_act", {"action": "click", "ref": "e1"}),
            ("web_fetch", {"url": "https://example.com"}),
            ("mcp_custom_tool", {"x": 1}),
            ("git", {"args": ["status"]}),
            ("bash", {"command": "ls"}),
            ("agent", {"mode": "research", "task": "look around"}),
        ]:
            tc = SimpleNamespace(id="1", name=name, arguments=args)
            assert not agent._writes_workspace(tc), f"{name} should not contend for workspace lock"
            assert agent._refusal(tc) is None

        # Actual workspace writers still defer to a held managed-task lock.
        write_tc = SimpleNamespace(id="2", name="write_file", arguments={"file_path": str(tmp_path / "x.txt"), "content": "hi"})
        assert agent._writes_workspace(write_tc)
        refusal = agent._refusal(write_tc)
        assert refusal is not None and "Workspace busy" in refusal
    finally:
        holder.release()


def test_edit_file_reports_concurrent_modification(tmp_path):
    from minicoder.tools.edit import EditFileTool, saw

    target = tmp_path / "shared.txt"
    target.write_text("alpha\nbeta\n", encoding="utf-8")
    saw(target)
    # Another session modifies the file on disk.
    target.write_text("alpha\ngamma\n", encoding="utf-8")
    out = EditFileTool().execute(str(target), "beta", "delta")
    assert "has changed since you last read it" in out
