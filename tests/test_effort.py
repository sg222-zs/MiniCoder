"""How long a model thinks: what can be chosen, how it is said, and what an error teaches."""

import json
from types import SimpleNamespace as NS

import pytest

from minicoder import effort, limits
from minicoder.anthropic_api import _chunks, httpx, to_request
from minicoder.config import Config
from minicoder.host import providers, settings
from minicoder.llm import LLM, LLMResponse, purpose

from .test_host import home, repo, script, window  # noqa: F401 -- fixtures
from .test_limits import _Service, chunk


class Service(_Service):
    """Refuses once with this message, if there is one, and then answers."""

    def __init__(self, refusal="", model="mine"):
        super().__init__(*([lambda _: f"400 {refusal}"] if refusal else []), *[lambda _: "ok"] * 3)
        self.llm.model = model


@pytest.mark.parametrize(("model", "levels"), [
    ("deepseek-v4.1-flash-1214", "low high max"), ("deepseek/deepseek-v4-pro", "low high max"), ("deepseek-chat", ""),
    ("gpt-5.5", "low medium high xhigh"), ("gpt-5.5-pro", "medium high xhigh"), ("gpt-6-astra", "low medium high xhigh max"), ("gpt-6-sol", "low medium high xhigh max"),
    ("us.anthropic.claude-opus-5-5", "low medium high xhigh max"), ("claude-haiku-5-5", "low medium high xhigh max"), ("claude-opus-5", "low medium high xhigh max"), ("claude-sonnet-4-6", "low medium high max"),
    ("claude-haiku-4-5-20251001", ""), ("gemini-3.5-flash", "low medium high"), ("gemini-4-neon", "low medium high xhigh"), ("qwen3.7-plus", ""), ("kimi-k3", "low high max"), ("glm-5.2", "high max"),
])
def test_levels_by_name(model, levels):
    assert effort.supported(model) == tuple(levels.split())


def test_an_unknown_model_and_one_that_was_told_about():
    assert effort.supported("my-own-model") is None
    assert effort.supported("deepseek-v4-pro", ["high", "low", "strange"]) == ("low", "high")
    assert effort.supported("deepseek-v4-pro", []) == ()


@pytest.mark.parametrize(("levels", "used"), [
    ("low medium high xhigh max", "low medium high xhigh"), ("low high max", "low high high max"), ("low medium high", "low medium high high"),
    ("medium high xhigh", "medium medium high xhigh"), ("low medium high max", "low medium high max"), ("high max", "high high high max"), ("low medium xhigh", "low medium xhigh xhigh"),
])
def test_what_a_model_calls_the_four_levels(levels, used):
    assert [effort.nearest(level, tuple(levels.split())) for level in effort.LEVELS] == used.split()
    assert effort.nearest("high", ()) == "" and effort.nearest("high", None) == "high"


def test_how_it_is_said():
    say = effort.parameters
    assert say("", "gpt-5.5", "openai") == {}
    assert say("max", "deepseek-v4-pro", "openai") == {"reasoning_effort": "max"}
    assert say("high", "anthropic/claude-opus-5.5", "openai", "openrouter.ai") == {"extra_body": {"reasoning": {"effort": "high"}}}
    assert say("low", "deepseek-v4-pro", "anthropic") == {"output_config": {"effort": "low"}}
    asked = to_request({"model": "claude-opus-5-5", "messages": [{"role": "user", "content": "x"}], **say("xhigh", "claude-opus-5-5", "anthropic")})
    assert asked["output_config"] == {"effort": "xhigh"} and asked["thinking"]["type"] == "adaptive"


def test_choices_of_older_versions_still_count(tmp_path, monkeypatch):
    monkeypatch.setenv("MINICODER_EFFORT", "max")
    assert Config.from_env().effort == "xhigh"
    monkeypatch.setenv("MINICODER_EFFORT", "banana")
    with pytest.raises(ValueError, match="low, medium, high, xhigh"):
        Config.from_env()
    settings.FILE.parent.mkdir(parents=True, exist_ok=True)
    settings.FILE.write_text('{"efforts": {"a": "max", "b": "none", "c": "high"}}')
    assert settings.read()["efforts"] == {"a": "xhigh", "b": "low", "c": "high"}


def test_a_list_of_models_may_say_it():
    levels = {level: {"supported": level != "xhigh"} for level in ("low", "medium", "high", "xhigh", "max")}
    assert effort.advertised({"id": "a/b", "reasoning": {"supported_efforts": ["high", "low"], "mandatory": False}}) == ["low", "high"]
    assert effort.advertised({"id": "x", "supported_reasoning_levels": [{"effort": "medium"}, {"effort": "ultra"}]}) == ["medium"]
    assert effort.advertised({"id": "claude-opus-4-6", "capabilities": {"effort": {"supported": True, **levels}}}) == ["low", "medium", "high", "max"]
    assert effort.advertised({"id": "x", "reasoning": {"supported_efforts": None}}) is None and effort.advertised({"id": "x"}) is None


# -- against a service ---------------------------------------------------------------------


def test_an_error_teaches_the_levels():
    service = Service("Unsupported value: 'xhigh' is not supported with the 'mine' model. Supported values are: 'low', 'medium', and 'high'.")
    model = service.llm
    assert model.effort_state() == {"chosen": "medium", "used": "", "levels": None}  # nobody has asked for it
    model.effort = "xhigh"
    assert model.effort_state() == {"chosen": "xhigh", "used": "xhigh", "levels": None}
    assert model.chat([{"role": "user", "content": "x"}]).content == "ok"
    assert [r.get("reasoning_effort") for r in service.seen] == ["xhigh", "high"]
    assert model.effort_state() == {"chosen": "xhigh", "used": "high", "levels": ["low", "medium", "high"]}
    assert limits.recall(model._key("mine"))["efforts"] == ["low", "medium", "high"]  # the next program knows


def test_a_model_that_cannot_think_gets_no_level():
    service = Service("Unknown parameter: 'reasoning_effort'.")
    model = service.llm
    model.effort = "high"
    assert model.chat([{"role": "user", "content": "x"}]).content == "ok"
    assert "reasoning_effort" not in service.seen[-1] and model.effort_state()["levels"] == []


def test_thinking_that_was_not_kept_is_made_up_for():
    service = Service("The `reasoning_content` in the thinking mode must be passed back to the API.", "deepseek-v4-pro")
    model = service.llm
    history = [{"role": "user", "content": "x"}, {"role": "assistant", "content": "a"}, {"role": "assistant", "content": "b", "reasoning_content": "hm"}]
    assert model.chat(history).content == "ok"
    assert [m.get("reasoning_content") for m in service.seen[-1]["messages"]] == [None, "", "hm"]
    assert LLMResponse(content="a", reasoning_content="hm").message["reasoning_content"] == "hm"


def _stream(*deltas, **call):
    """Chunks like those of the openai package, which keeps fields that it does not know."""
    chunks = [chunk() for _ in deltas]
    for one, fields in zip(chunks, deltas):
        vars(one.choices[0].delta).update(fields)
    function = NS(name="bash", arguments="{}")
    return [*chunks, chunk(tool_calls=[NS(index=0, id="c", function=function, **call)]), chunk(finish="tool_calls", usage=NS(prompt_tokens=1, completion_tokens=1))]


def test_openrouter_and_gemini_get_their_thinking_back_and_nobody_else_does():
    signature = {"google": {"thought_signature": "sig"}}
    service = Service()
    service.answers.insert(0, lambda _: _stream(
        {"reasoning": "a", "reasoning_details": [{"type": "reasoning.text", "text": "a", "index": 0}]},
        {"reasoning": "b", "reasoning_details": [{"type": "reasoning.text", "text": "b", "index": 0, "signature": "s"}]}, extra_content=signature))
    model, shown = service.llm, []
    reply = model.chat([{"role": "user", "content": "x"}], on_reasoning=shown.append)
    assert shown == ["a", "b"]
    history = json.loads(json.dumps([{"role": "user", "content": "x"}, reply.message, {"role": "tool", "tool_call_id": "c", "content": "ok"}]))
    model.chat(history)
    sent = service.seen[-1]["messages"][1]
    assert sent["reasoning_details"] == [{"type": "reasoning.text", "text": "ab", "index": 0, "signature": "s"}]
    assert sent["tool_calls"][0]["extra_content"] == signature and "thoughts" not in sent
    model.model = "another"
    model.chat(history)
    assert service.seen[-1]["messages"][1].keys() == {"role", "content", "tool_calls"} and "extra_content" not in str(service.seen[-1])


def test_a_service_that_refuses_its_thinking_is_asked_without_and_keeps_its_levels():
    service = Service("messages.1: Invalid `signature` in `thinking` block", "gpt-5.5")
    model = service.llm
    call = {"id": "c", "type": "function", "function": {"name": "bash", "arguments": "{}"}}
    history = [{"role": "user", "content": "x"}, {"role": "assistant", "content": None, "tool_calls": [call], "thoughts": {"of": model._source("gpt-5.5"), "details": [{"type": "x"}]}},
               {"role": "tool", "tool_call_id": "c", "content": "ok"}]
    for _ in range(2):
        assert model.chat(history).content == "ok"
    assert ["reasoning_details" in r["messages"][1] for r in service.seen] == [True, False, False]
    assert model.effort_state()["levels"] == ["low", "medium", "high", "xhigh"] and service.seen[-1]["reasoning_effort"] == "medium"


def test_signed_blocks_of_anthropic_go_back_as_they_came_and_where_they_stood():
    events = [{"type": "message_start", "message": {}}]
    parts = [({"type": "thinking", "thinking": ""}, [{"type": "thinking_delta", "thinking": "h"}, {"type": "thinking_delta", "thinking": "m"}, {"type": "signature_delta", "signature": "s1"}]),
             ({"type": "text", "text": ""}, [{"type": "text_delta", "text": "Look."}]), ({"type": "redacted_thinking", "data": "zz"}, []),
             ({"type": "text", "text": ""}, [{"type": "text_delta", "text": "Then."}]), ({"type": "tool_use", "id": "c", "name": "bash", "input": {}}, [{"type": "input_json_delta", "partial_json": "{}"}])]
    for i, (block, deltas) in enumerate(parts):
        events += [{"type": "content_block_start", "index": i, "content_block": block}, *({"type": "content_block_delta", "index": i, "delta": d} for d in deltas), {"type": "content_block_stop", "index": i}]
    events += [{"type": "message_delta", "delta": {"stop_reason": "tool_use"}}, {"type": "message_stop"}]
    body = "".join(f"data: {json.dumps(e)}\n\n" for e in events)
    model = LLM("claude-opus-5-5", "k", "http://one.test/v1", protocol="anthropic")
    reply = model._drain(_chunks(httpx.Response(200, text=body, request=httpx.Request("POST", "http://one.test"))), None, None)
    assert reply.content == "Look.Then." and reply.reasoning_content is None
    history = [{"role": "user", "content": "x"}, reply.message, {"role": "tool", "tool_call_id": "c", "content": "ok"}]
    sent = to_request({"model": model.model, "messages": model._with_thoughts(history, model.model)})["messages"][1]["content"]
    assert sent == [{"type": "thinking", "thinking": "hm", "signature": "s1"}, {"type": "text", "text": "Look."}, {"type": "redacted_thinking", "data": "zz"},
                    {"type": "text", "text": "Then."}, {"type": "tool_use", "id": "c", "name": "bash", "input": {}}]
    plain = to_request({"model": "other", "messages": model._with_thoughts(history, "other")})["messages"][1]["content"]
    assert [b["type"] for b in plain] == ["text", "tool_use"]


def test_calls_around_the_conversation_do_not_think_for_minutes():
    service = Service(model="deepseek-v4-pro")
    model = service.llm
    model.effort = "xhigh"
    with purpose("memory"):
        model.chat([{"role": "user", "content": "x"}])
    model.chat([{"role": "user", "content": "x"}])
    assert [r["reasoning_effort"] for r in service.seen] == ["high", "max"]


def test_the_choice_stays_with_the_conversation(window, script, home):  # noqa: F811
    script["hi"] = ["ok"]
    s = window.open()
    assert window.wait(s, "ready")["effort"] == {"chosen": "medium", "used": "medium", "levels": ["low", "medium", "high", "xhigh"]}  # gpt-5.5
    window.send("set_effort", session_id=s, effort="xhigh", model="gpt-5.5")
    assert window.wait(s, "effort_changed")["effort"]["used"] == "xhigh"
    window.send("user_message", session_id=s, text="hi")
    window.wait(s, "session_saved")
    window.send("set_effort", session_id=s, effort="huge")
    window.until(lambda: window.problems)
    window.ask("close_session", session_id=s)
    window.until(lambda: s in window.closed)
    window.logs.pop(s)
    window.ask("open_session", session_id=s)
    window.until(lambda: window.find(s, "ready"))
    assert window.find(s, "ready")["effort"]["chosen"] == "xhigh"
    shown = window.ask("settings")
    assert shown["values"]["efforts"] == {"gpt-5.5": "xhigh"}  # what a new conversation begins with
    assert shown["providers"][0]["efforts"]["gpt-5.5"] == ["low", "medium", "high", "xhigh"]
    other = window.open()
    assert window.wait(other, "ready")["effort"]["chosen"] == "medium"  # the page asks for it


def test_settings_take_only_levels():
    settings.save({"efforts": {"a": "xhigh"}})
    for bad in ({"a": "huge"}, {"a": 1}, []):
        with pytest.raises(ValueError):
            settings.save({"efforts": bad})
    assert json.loads(settings.FILE.read_text()) == {"efforts": {"a": "xhigh"}} and providers.FILE
    assert LLM.effort == ""
