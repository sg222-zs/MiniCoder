"""Estimated-cost budget checks in the provider layer."""

import sys
import threading
import time
import types
from unittest import mock

import pytest

from minicoder.config import Config
from minicoder.context import estimate_tokens
from minicoder.llm import LLM, BudgetExceededError, LiteLLM, estimate_request


def _stream(content="ok", prompt=1000, completion=500):
    usage = types.SimpleNamespace(prompt_tokens=prompt, completion_tokens=completion)
    delta = types.SimpleNamespace(content=content, tool_calls=None)
    return iter([types.SimpleNamespace(usage=usage, choices=[types.SimpleNamespace(delta=delta)])])


def _llm(budget, model="gpt-4o-mini"):
    llm = LLM(model=model, api_key="sk-test", max_cost_usd=budget)
    llm.client = mock.Mock()
    return llm


def test_minimax_m4_budget_uses_the_models_token_rates(monkeypatch, tmp_path):
    monkeypatch.setattr("minicoder.llm.PRICING_FILE", tmp_path / "pricing.json")
    llm = _llm(0.002, model="MiniMax-M4")
    llm.client.chat.completions.create.return_value = _stream(prompt=1000, completion=500)
    llm.chat(messages=[{"role": "user", "content": "hi"}])

    assert llm.estimated_cost == pytest.approx(0.00235)
    with pytest.raises(RuntimeError, match="reached the budget"):
        llm.chat(messages=[{"role": "user", "content": "again"}])
    llm.client.chat.completions.create.assert_called_once()


def test_config_reads_optional_budget(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("MINICODER_MAX_COST_USD", raising=False)
    assert Config.from_env().max_cost_usd is None
    monkeypatch.setenv("MINICODER_MAX_COST_USD", "1.25")
    assert Config.from_env().max_cost_usd == 1.25
    monkeypatch.setenv("MINICODER_MAX_COST_USD", "0")
    assert Config.from_env().max_cost_usd == 0


@pytest.mark.parametrize("value", ["-1", "nan", "inf", "not-a-number"])
def test_config_rejects_invalid_budget(monkeypatch, tmp_path, value):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MINICODER_MAX_COST_USD", value)
    with pytest.raises(ValueError, match="MINICODER_MAX_COST_USD"):
        Config.from_env()


def test_zero_budget_blocks_before_the_first_provider_call():
    llm = _llm(0)
    with pytest.raises(RuntimeError, match="budget") as blocked:
        llm.chat(messages=[{"role": "user", "content": "hi"}])
    assert type(blocked.value).__name__ == "BudgetExceededError"
    llm.client.chat.completions.create.assert_not_called()


@pytest.mark.parametrize("budget", [0.00045, 0.0001])
def test_completed_response_can_reach_budget_but_next_call_stops(budget):
    llm = _llm(budget)
    create = llm.client.chat.completions.create
    create.return_value = _stream()

    first = llm.chat(messages=[{"role": "user", "content": "hi"}])
    assert first.content == "ok"
    assert llm.estimated_cost == pytest.approx(0.00045)

    with pytest.raises(RuntimeError, match="budget") as blocked:
        llm.chat(messages=[{"role": "user", "content": "again"}])
    assert type(blocked.value).__name__ == "BudgetExceededError"
    assert create.call_count == 1


def test_unknown_price_blocks_later_calls_instead_of_ignoring_budget():
    llm = _llm(1, model="custom-unpriced-model")
    create = llm.client.chat.completions.create
    create.return_value = _stream()

    assert llm.chat(messages=[{"role": "user", "content": "hi"}]).content == "ok"
    with pytest.raises(RuntimeError, match="pricing") as blocked:
        llm.chat(messages=[{"role": "user", "content": "again"}])
    assert type(blocked.value).__name__ == "BudgetExceededError"
    assert create.call_count == 1


def test_budget_also_guards_litellm_backend():
    fake = types.ModuleType("litellm")
    fake.completion = mock.MagicMock()
    sys.modules["litellm"] = fake
    try:
        llm = LiteLLM(model="openai/gpt-4o-mini", max_cost_usd=0)
        with pytest.raises(RuntimeError, match="budget"):
            llm.chat(messages=[{"role": "user", "content": "hi"}])
        fake.completion.assert_not_called()
    finally:
        sys.modules.pop("litellm", None)


def test_configured_budget_serializes_shared_llm_calls():
    llm = _llm(1)
    create = llm.client.chat.completions.create
    barrier = threading.Barrier(2)
    state = {"active": 0, "peak": 0}
    state_lock = threading.Lock()

    def streaming_call(**kwargs):
        def chunks():
            with state_lock:
                state["active"] += 1
                state["peak"] = max(state["peak"], state["active"])
            time.sleep(0.05)
            usage = types.SimpleNamespace(prompt_tokens=1, completion_tokens=1)
            delta = types.SimpleNamespace(content="ok", tool_calls=None)
            yield types.SimpleNamespace(usage=usage, choices=[types.SimpleNamespace(delta=delta)])
            with state_lock:
                state["active"] -= 1

        return chunks()

    create.side_effect = streaming_call
    errors = []

    def worker():
        try:
            barrier.wait(timeout=2)
            llm.chat(messages=[{"role": "user", "content": "hi"}])
        except (RuntimeError, TypeError, ValueError) as exc:  # captured for one main assertion
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=3)

    assert not errors
    assert create.call_count == 2
    assert state["peak"] == 1


# --- pre-request estimate (改造 H) -------------------------------------------------
# gpt-4o-mini: $0.15 per million input tokens, $0.60 per million output tokens

HI = [{"role": "user", "content": "hi"}]


def _capped(budget, max_tokens=1000, model="gpt-4o-mini", **kwargs):
    llm = LLM(model=model, api_key="sk-test", max_cost_usd=budget, max_tokens=max_tokens, **kwargs)
    llm.client = mock.Mock()
    llm.client.chat.completions.create.side_effect = lambda **_: _stream()
    return llm


def test_request_estimate_counts_messages_tool_schemas_and_the_output_cap():
    tools = [{"type": "function", "function": {"name": "bash", "description": "run a command " * 50}}]
    bare, _ = estimate_request({"messages": HI})
    with_tools, cap = estimate_request({"messages": HI, "tools": tools, "max_tokens": 1000})
    assert bare == estimate_tokens(HI)
    assert with_tools > bare + 100
    assert cap == 1000
    # the name _adapt_rejected_param switches to for newer OpenAI models
    assert estimate_request({"messages": HI, "max_completion_tokens": 7})[1] == 7
    assert estimate_request({"messages": HI})[1] == 0


def test_request_that_could_exceed_the_budget_is_never_sent():
    llm = _capped(0.0005)  # 1000 output tokens alone could cost $0.0006
    with pytest.raises(BudgetExceededError, match="Request not sent") as blocked:
        llm.chat(messages=HI)
    llm.client.chat.completions.create.assert_not_called()
    assert "at most 1000 output tokens" in str(blocked.value)
    assert llm.estimated_cost == 0


def test_spent_plus_upcoming_is_what_counts():
    llm = _capped(0.001)  # each call: worst case ~$0.0006, actually $0.00045
    assert llm.chat(messages=HI).content == "ok"
    with pytest.raises(BudgetExceededError, match=r"\$0\.000450 already spent"):
        llm.chat(messages=HI)
    assert llm.client.chat.completions.create.call_count == 1
    assert llm.estimated_cost < llm.max_cost_usd  # stopped before, not after


def test_long_input_alone_can_exceed_the_budget():
    llm = _capped(0.001, max_tokens=1)
    assert llm.chat(messages=HI).content == "ok"
    with pytest.raises(BudgetExceededError, match="Request not sent"):
        llm.chat(messages=[{"role": "user", "content": "word " * 20_000}])


def test_fallback_model_is_checked_at_its_own_price(monkeypatch):
    from openai import APITimeoutError

    monkeypatch.setattr("minicoder.llm.time.sleep", lambda _: None)
    llm = _capped(0.001, fallback_models=["gpt-5.5"])  # $30 per million output tokens
    served = []

    def create(**params):
        served.append(params["model"])
        raise APITimeoutError(request=types.SimpleNamespace(headers={}))

    llm.client.chat.completions.create.side_effect = create
    with pytest.raises(BudgetExceededError, match="on gpt-5.5"):
        llm.chat(messages=HI)
    assert set(served) == {"gpt-4o-mini"}


def test_unpriced_model_has_no_estimate_and_keeps_the_old_rule():
    llm = _capped(0.000001, model="custom-unpriced-model")
    assert llm.chat(messages=HI).content == "ok"
    with pytest.raises(BudgetExceededError, match="pricing is missing"):
        llm.chat(messages=HI)


def test_without_a_budget_nothing_is_estimated(monkeypatch):
    monkeypatch.setattr("minicoder.llm.estimate_request", mock.Mock(side_effect=AssertionError))
    llm = _capped(None)
    assert llm.chat(messages=HI).content == "ok"


def test_litellm_backend_estimates_too():
    fake = types.ModuleType("litellm")
    fake.completion = mock.MagicMock()
    sys.modules["litellm"] = fake
    try:
        llm = LiteLLM(model="gpt-4o-mini", max_cost_usd=0.0005, max_tokens=1000)
        with pytest.raises(BudgetExceededError, match="Request not sent"):
            llm.chat(messages=HI)
        fake.completion.assert_not_called()
    finally:
        sys.modules.pop("litellm", None)
