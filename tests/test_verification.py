"""Desktop acceptance through real engine pipes, with a local scripted model."""

import pytest

from minicoder import verification
from minicoder.runs import options

from .test_host import home, repo, script, window  # noqa: F401
from .test_resume import engine, posix, saved  # noqa: F401
from .test_serve import process  # noqa: F401

PASS = '{"ok": true, "reason": "matches the requested output"}'
FAIL = '{"ok": false, "reason": "missing row"}'
READ = [("read_file", {"file_path": "a.txt"})]
WRITE = [("write_file", {"file_path": "a.txt", "content": "updated"})]


def test_host_shows_checked_version_and_detects_external_edit(window, repo, script):  # noqa: F811
    script["draft"] = [READ, "done"]
    script["acceptance"] = [PASS]
    sid = window.open()
    window.send("user_message", session_id=sid, text="draft", task={"acceptance": "check content"})
    assert window.wait(sid, "task_updated")["task"]["verification"]["status"] == "checking"
    task = window.wait(sid, "turn_finished")["task"]
    assert task["status"] == "verified" and task["tokens"] == 45
    window.wait(sid, "session_saved")
    assert window.ask("projects")[0]["sessions"][0]["task"]["status"] == "verified"
    (repo / "a.txt").write_text("two\n")
    window.send("finish_task", session_id=sid, id=task["id"])
    stale = window.wait(sid, "task_updated", 1)["task"]
    assert stale["status"] == "attention" and stale["verification"]["status"] == "stale"
    window.wait(sid, "session_saved", 1)
    assert window.ask("projects")[0]["sessions"][0]["task"]["reason"] == "stale"


def test_approval_dossier_scoped_and_repair_then_pass(engine, tmp_path):  # noqa: F811
    proc, c, requests = engine(["old secret", "pinned", WRITE, READ, "ready", FAIL, READ, "fixed", PASS, "ordinary"])
    sid = c.wait("ready")["session_id"]
    for text in ("unrelated task", "/pin refund leave refunds alone"):
        c.say(text)
        c.wait("session_saved")
    c.send("user_message", text="update", task={"acceptance": "check output"})
    end = c.wait("turn_finished")
    assert end["task"]["status"] == "verified"
    assert end["task"]["tokens"] == 105 and end["usage"]["by_purpose"]["goal check"]["calls"] == 2
    c.wait("session_saved")
    report = saved(tmp_path, sid)["task"]["verification"]
    assert report["checks"] == 2 and report["status"] == "met" and report["changes"] == 1
    assert "output" not in report["sources"][0]
    for index in (5, 8):
        req = requests[index]
        assert not req.get("tools") and len(req["messages"]) == 2
        prompt = req["messages"][1]["content"]
        assert "unrelated task" not in prompt and "old secret" not in prompt
        assert "leave refunds alone" in prompt and "a.txt" in prompt and "updated" in prompt
    assert "missing row" in str(requests[6])
    c.say("ordinary")
    assert "task" not in c.wait("turn_finished")
    c.send("shutdown")
    assert proc.wait(5) == 0


@pytest.mark.parametrize("bad, state", [("bad json", "error"), ('{"ok":false,"impossible":true,"reason":"no input"}', 'impossible')])
def test_judge_failure_cannot_pass(process, tmp_path, bad, state):  # noqa: F811
    (tmp_path / "a.txt").write_text("a")
    _, c = process([READ, "done", bad])
    c.send("user_message", text="verify", task={"acceptance": "check"})
    task = c.wait("turn_finished")["task"]
    assert task["status"] == "attention" and task["verification"]["status"] == state


def test_no_evidence_and_repeated_claims_stop_without_judge(process):  # noqa: F811
    _, c = process(["done", "really done"], MINICODER_GOAL_MAX_BLOCKS="1")
    c.send("user_message", text="verify", task={"acceptance": "tests passed"})
    task = c.wait("turn_finished")["task"]
    assert task["status"] == "attention" and task["tokens"] == 30
    assert task["verification"]["status"] == "blocked" and "evidence" in task["verification"]["reason"]


def test_command_receipt_invalidated_by_later_write(engine):  # noqa: F811
    command = [("bash", {"command": "echo good"})]
    _, c, requests = engine([command, WRITE, "done", command, "rechecked", PASS])
    c.send("user_message", text="update", task={"check_command": "echo good"})
    task = c.wait("turn_finished")["task"]
    assert task["status"] == "verified" and task["verification"]["checks"] == 2
    assert "exact requested check" in str(requests[3])
    assert task["verification"]["sources"] == [{"batch": 3, "tool": "bash", "required": True, "ok": True, "exit_code": 0}]


@posix
def test_nonzero_and_spoofed_output_do_not_pass(process):  # noqa: F811
    command = "echo passed; exit 2"
    _, c = process([[("bash", {"command": command})], "done", [("bash", {"command": "echo passed"})], "done"],
                   MINICODER_MODE="full", MINICODER_GOAL_MAX_BLOCKS="1")
    c.send("user_message", text="verify", task={"check_command": command})
    task = c.wait("turn_finished")["task"]
    assert task["status"] == "attention" and task["verification"]["sources"][0]["exit_code"] == 2


@posix
def test_background_finished_and_reopened_version(process, tmp_path):  # noqa: F811
    command = "sleep 0.3; echo all-green"
    proc, c = process([[("bash", {"command": command, "run_in_background": True})], "waiting", "finished", PASS],
                      MINICODER_MODE="full", MINICODER_BACKGROUND="1", MINICODER_AUTOSAVE="1")
    sid = c.wait("ready")["session_id"]
    c.send("user_message", text="test", task={"check_command": command})
    task = c.wait("turn_finished")["task"]
    assert task["status"] == "verified" and task["verification"]["sources"][0]["exit_code"] == 0
    c.wait("session_saved")
    c.send("shutdown")
    assert proc.wait(5) == 0
    (tmp_path / "changed").touch()
    _, c = process([], "--resume", sid, MINICODER_AUTOSAVE="1")
    assert c.wait("ready")["task"]["reason"] == "stale"


def test_snapshot_limit_and_sensitive_excerpt(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "file").touch()
    monkeypatch.setattr(verification, "MAX_ENTRIES", 0)
    assert verification.snapshot() is None
    assert "canary" not in verification.excerpt("token=canary")
    for bad in (True, 1, "git status\nrm", "x" * 1001):
        with pytest.raises(ValueError):
            options({"check_command": bad})


def test_separate_judge_costs_count_toward_each_task(process, tmp_path):  # noqa: F811
    (tmp_path / "a.txt").write_text("content")
    _, c = process([READ, "ok", PASS, READ, "ok", PASS], MINICODER_JUDGE_MODEL="separate-checker")
    for i in (1, 2):
        c.send("user_message", text="check", task={"acceptance": "verify content"})
        event = c.wait("turn_finished")
        assert event["task"]["tokens"] == 45 and event["task"]["status"] == "verified"
        assert event["usage"]["by_purpose"]["goal check"]["calls"] == i
        assert event["usage"]["prompt_tokens"] == i * 30


@pytest.mark.parametrize("action", ["change", "exhaust", "tool"])
def test_no_pass_if_workspace_changes_budget_expires_or_judge_calls_tools(tmp_path, monkeypatch, action):
    from minicoder.demo import ScriptedLLM
    from minicoder.llm import LLMResponse

    from .test_events import _Tool, calls
    from .test_serve import serve

    monkeypatch.chdir(tmp_path)

    class Checker(ScriptedLLM):
        def chat(self, messages, tools=None, **kwargs):
            if tools is not None:
                return super().chat(messages, tools, **kwargs)
            assert len(messages) == 2 and "independent completion checker" in messages[0]["content"]
            if action == "change":
                (tmp_path / "file").write_text("different")
            elif action == "exhaust":
                self.total_completion_tokens += 500000
            else:
                return calls("bash")
            return LLMResponse(content=PASS)

    def drive(client):
        client.send("user_message", text="verify", task={"acceptance": "verify output"})
        client.wait("turn_finished")

    _, events = serve(None, drive, [_Tool()], llm=Checker([calls("read_file"), LLMResponse(content="ok")]))
    task = next(e["task"] for e in events if e["type"] == "turn_finished")
    assert task["status"] == "attention"
    assert task["verification"]["status"] == {"change": "stale", "exhaust": "incomplete", "tool": "error"}[action]
    assert [e["name"] for e in events if e["type"] == "tool_started"] == ["read_file"]
