"""Interactive clarifying questions (ask_user), post-turn follow-up cards (suggest_next),
per-mode frequency caps, timeout safe fallback, and host/settings wiring."""

import json
import os
import threading
import time

from minicoder import Agent
from minicoder.demo import ScriptedLLM
from minicoder.host import settings
from minicoder.host.engine import Engine, closing_events
from minicoder.llm import LLMResponse, ToolCall
from minicoder.permissions import Permission
from minicoder.serve import Server
from minicoder.tools.ask_user import AskUserTool, SuggestNextTool

from .test_events import check_stream
from .test_serve import Client


def _run_server(script, client_code, *, mode="review", plan_mode=False, ask_mode="auto", ask_timeout=60, suggest_next=True):
    """Run Server on the main thread (required by signal.signal) and client_code on a worker."""
    (in_r, in_w), (out_r, out_w) = os.pipe(), os.pipe()
    client = Client(in_w, out_r)
    server = Server(os.fdopen(in_r, "rb"), os.fdopen(out_w, "wb"))
    perm = Permission(mode=mode, ask=server.ask)
    agent = Agent(
        llm=ScriptedLLM(script),
        tools=[AskUserTool(server.ask_user), SuggestNextTool()],
        permission=perm,
        on_event=server.events,
    )
    agent.plan_mode = plan_mode
    agent.ask_mode = ask_mode
    agent.ask_timeout = ask_timeout
    agent.suggest_next_enabled = suggest_next
    failure = []

    def drive():
        try:
            client.wait("ready")
            client_code(client)
            os.close(in_w)
        except BaseException as exc:  # noqa: BLE001
            failure.append(exc)
            server.shutdown()
        client.drain()

    thread = threading.Thread(target=drive, daemon=True)
    thread.start()
    code = server.run(agent)
    server._writer.close()
    thread.join(10)
    os.close(out_r)
    if failure:
        raise failure[0]
    assert code == 0
    check_stream(client.events)
    return agent, client.events


def _ask_call(call_id="c1", *, impact="low", multi=False):
    return LLMResponse(
        content="",
        tool_calls=[
            ToolCall(
                id=call_id,
                name="ask_user",
                arguments={
                    "questions": [
                        {
                            "id": "scope",
                            "header": "Scope",
                            "question": "Which refactoring scope should we use?",
                            "multi_select": multi,
                            "impact": impact,
                            "options": [
                                {"label": "Refactor shared API", "description": "Cleaner long term", "recommended": True},
                                {"label": "Local module only", "description": "Minimal reversible change", "safe": True},
                            ],
                        }
                    ]
                },
            )
        ],
    )


def test_ask_user_answered_by_client():
    def drive(client):
        client.say("improve parsing")
        req = client.wait("question_requested")
        assert req["timeout_s"] == 60
        assert req["questions"][0]["options"][1]["safe"] is True
        client.send("question_response", request_id=req["request_id"], action="answer", answers={"scope": ["Refactor shared API"]})
        res = client.wait("question_resolved")
        assert res["status"] == "answered"
        assert res["answers"] == {"scope": ["Refactor shared API"]}
        assert client.wait("turn_finished")["status"] == "done"

    agent, _ = _run_server([_ask_call(), LLMResponse(content="Done with chosen scope.")], drive, mode="review", ask_timeout=60)
    tool_msg = next(m for m in agent.messages if m.get("role") == "tool")
    assert "User answered:" in tool_msg["content"]
    assert "Refactor shared API" in tool_msg["content"]


def test_ask_user_timeout_auto_selects_safe_option_not_recommended():
    def drive(client):
        client.say("update module")
        req = client.wait("question_requested")
        assert req["timeout_s"] == 1
        res = client.wait("question_resolved", timeout=5)
        assert res["status"] == "timed_out"
        assert res["answers"] == {"scope": ["Local module only"]}
        client.wait("turn_finished")

    agent, _ = _run_server([_ask_call(impact="low"), LLMResponse(content="Used safe default.")], drive, mode="review", ask_timeout=1)
    tool_msg = next(m for m in agent.messages if m.get("role") == "tool")
    assert "Auto-selected the safe default" in tool_msg["content"]
    assert "Local module only" in tool_msg["content"]


def test_ask_user_hold_pauses_countdown_and_resume_allows_answer():
    def drive(client):
        client.say("update module")
        req = client.wait("question_requested")
        client.send("question_hold", request_id=req["request_id"], held=True)
        time.sleep(1.3)
        assert not any(e["type"] == "question_resolved" for e in client.events)
        client.send("question_response", request_id=req["request_id"], action="answer", answers={"scope": ["Refactor shared API"]})
        res = client.wait("question_resolved")
        assert res["status"] == "answered"
        client.wait("turn_finished")

    _run_server([_ask_call(impact="low"), LLMResponse(content="Answered after hold.")], drive, mode="review", ask_timeout=1)


def test_high_impact_and_plan_mode_never_auto_timeout():
    def drive(client):
        client.say("delete old storage")
        req = client.wait("question_requested")
        assert req["timeout_s"] == 0
        client.send("question_response", request_id=req["request_id"], action="dismiss")
        res = client.wait("question_resolved")
        assert res["status"] == "dismissed"
        client.wait("turn_finished")

    _run_server([_ask_call(impact="high"), LLMResponse(content="Done.")], drive, mode="auto", ask_timeout=30)


def test_mode_gating_and_per_turn_quota():
    # Auto mode: low-impact question prompts with timeout so the user sees the card and it auto-resolves if AFK.
    def drive_auto(client):
        client.say("clean up")
        req = client.wait("question_requested")
        assert req["timeout_s"] == 1
        res = client.wait("question_resolved", timeout=5)
        assert res["status"] == "timed_out"
        assert res["answers"] == {"scope": ["Local module only"]}
        client.wait("turn_finished")

    _run_server([_ask_call(impact="low"), LLMResponse(content="Auto done.")], drive_auto, mode="auto", ask_timeout=1)

    # Full mode: even high-impact question auto-resolves without prompting ("Asks nothing").
    _, events_full = _run_server(
        [_ask_call(impact="high"), LLMResponse(content="Full done.")],
        lambda c: (c.say("clean up"), c.wait("turn_finished")),
        mode="full",
        ask_timeout=60,
    )
    assert not any(e["type"] == "question_requested" for e in events_full)

    # Review mode: 1st ask prompts, 2nd ask in same turn hits quota and auto-falls back.
    def drive_quota(client):
        client.say("multi step")
        req = client.wait("question_requested")
        client.send("question_response", request_id=req["request_id"], action="answer", answers={"scope": ["Local module only"]})
        client.wait("turn_finished")

    agent_q, events_q = _run_server([_ask_call("c1"), _ask_call("c2"), LLMResponse(content="Done after 1 ask.")], drive_quota, mode="review")
    assert len([e for e in events_q if e["type"] == "question_requested"]) == 1
    tool_msgs = [m["content"] for m in agent_q.messages if m.get("role") == "tool"]
    assert "Question limit (1) reached" in tool_msgs[1]


def test_suggest_next_emits_followup_card_and_skips_in_plan_mode():
    call = LLMResponse(
        content="",
        tool_calls=[
            ToolCall(
                id="s1",
                name="suggest_next",
                arguments={
                    "summary": "Project management merged and CI passed.",
                    "question": "Start image & document upload next?",
                    "actions": [
                        {"label": "Start O", "prompt": "Start implementing image & document upload", "primary": True},
                        {"label": "Not now", "prompt": ""},
                    ],
                },
            )
        ],
    )

    def drive_normal(client):
        client.say("commit and push")
        sug = client.wait("followup_suggested")
        assert sug["question"] == "Start image & document upload next?"
        assert sug["actions"][0]["primary"] is True
        assert client.wait("turn_finished")["status"] == "done"

    _run_server([call, LLMResponse(content="All pushed and verified.")], drive_normal, mode="review")

    # Plan mode skips suggest_next because Plan has its own .plan-ready card.
    _, events_plan = _run_server(
        [call, LLMResponse(content="Here is the plan.")],
        lambda c: (c.say("make a plan"), c.wait("turn_finished")),
        mode="review",
        plan_mode=True,
    )
    assert not any(e["type"] == "followup_suggested" for e in events_plan)


def test_engine_waiting_status_and_crash_closing_events():
    eng = Engine("s1", os.getcwd())
    eng._proc = type("P", (), {"returncode": None})()
    eng._append({"type": "ready", "mode": "review", "plan_mode": False})
    eng._append({"type": "turn_started", "turn_id": "turn_1", "text": "hi"})
    assert eng.status == "running"
    eng._append({"type": "question_requested", "request_id": "question_1", "questions": [], "timeout_s": 60})
    assert eng.status == "waiting"

    closed = closing_events(eng.log)
    assert any(e["type"] == "question_resolved" and e["request_id"] == "question_1" and e["status"] == "interrupted" for e in closed)

    eng._append({"type": "question_resolved", "request_id": "question_1", "status": "answered", "answers": {}})
    assert eng.status == "running"


def test_settings_ask_options_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "FILE", tmp_path / "settings.json")
    for var in ("MINICODER_ASK_MODE", "MINICODER_ASK_TIMEOUT", "MINICODER_SUGGEST_NEXT"):
        monkeypatch.delenv(var, raising=False)
    assert settings.read()["ask_mode"] == "auto"
    assert settings.read()["ask_timeout"] == 60
    assert settings.read()["suggest_next"] is True

    settings.save({"ask_mode": "plan", "ask_timeout": 0, "suggest_next": False})
    saved = settings.read()
    assert saved["ask_mode"] == "plan"
    assert saved["ask_timeout"] == 0
    assert saved["suggest_next"] is False
    env = settings.environment()
    assert env["MINICODER_ASK_MODE"] == "plan"
    assert env["MINICODER_ASK_TIMEOUT"] == "0"
    assert env["MINICODER_SUGGEST_NEXT"] == "0"
    assert json.loads((tmp_path / "settings.json").read_text(encoding="utf-8"))["ask_timeout"] == 0
