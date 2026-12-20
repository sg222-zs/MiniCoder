"""Several model services, and the second protocol."""

import http.server
import json
import os
import threading

import pytest

from minicoder import Config
from minicoder.anthropic_api import to_request
from minicoder.host import engine, providers, settings
from minicoder.host.sessions import Host
from minicoder.llm import LLM

from .test_host import home, repo, script, window  # noqa: F401 -- fixtures


class Service(http.server.BaseHTTPRequestHandler):
    """server.routes: {"GET /v1/models": (status, body)}. A list is a stream."""

    def do_GET(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.server.seen.append((self.command, self.path, dict(self.headers), json.loads(body) if body else None))
        status, answer = self.server.routes.get(f"{self.command} {self.path.split('?')[0]}", (404, {"error": {"message": "nothing here"}}))
        self.send_response(status)
        if status == 302:
            self.send_header("Location", answer)
        self.end_headers()
        if isinstance(answer, list):
            self.wfile.write("".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in answer).encode())
        else:
            self.wfile.write(answer.encode() if isinstance(answer, str) else json.dumps(answer).encode())

    do_POST = do_GET

    def log_message(self, *args):
        pass


@pytest.fixture
def service():
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Service)
    server.routes, server.seen = {}, []
    server.url = f"http://127.0.0.1:{server.server_port}"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def clean(monkeypatch, tmp_path):
    for name in list(os.environ):
        if name.startswith(("MINICODER_", "OPENAI_")) or name.endswith("_API_KEY"):
            monkeypatch.delenv(name)
    monkeypatch.setenv("MINICODER_BROWSER_WINDOW", "0")
    monkeypatch.setattr(engine, "LOG_DIR", tmp_path / "web")
    monkeypatch.chdir(tmp_path)
    return monkeypatch


MODELS = {"data": [{"id": "b"}, {"id": "a"}]}
A = {"name": "A", "base_url": "https://a.example", "models": ["m1", "m2"]}


# -- asking a service --------------------------------------------------------------------


@pytest.mark.parametrize(("typed", "protocol", "expected"), [
    ("https://x.y", "openai", ["https://x.y/v1", "https://x.y"]),
    ("https://x.y/", "openai", ["https://x.y/v1", "https://x.y"]),
    ("https://x.y/v1/", "openai", ["https://x.y/v1"]),
    ("https://x.y/v1/chat/completions", "openai", ["https://x.y/v1"]),
    ("https://x.y/api/paas/v4", "openai", ["https://x.y/api/paas/v4"]),
    ("https://x.y/openai", "openai", ["https://x.y/openai", "https://x.y/openai/v1"]),
    ("https://x.y/anthropic", "anthropic", ["https://x.y/anthropic/v1"]),
    ("https://x.y/v1/messages", "anthropic", ["https://x.y/v1"]),
])
def test_what_people_type_as_an_address(typed, protocol, expected):
    assert providers.addresses(typed, protocol) == expected


def test_probe_finds_the_models(service):
    service.routes["GET /v1/models"] = 200, MODELS
    found = providers.probe({"base_url": service.url}, "K")
    assert (found["endpoint"], found["models"]) == (f"{service.url}/v1", ["a", "b"])
    assert service.seen[0][2]["Authorization"] == "Bearer K"
    providers.probe({"base_url": service.url, "protocol": "anthropic", "auth": "x-api-key"}, "K")
    sent = service.seen[-1][2]
    assert sent["x-api-key"] == "K" and sent["anthropic-version"] and "Authorization" not in sent


def test_probe_tries_the_other_address_and_a_named_model(service):
    service.routes |= {"GET /v1/models": (200, "<html>home page"), "GET /models": (200, MODELS)}
    assert providers.probe({"base_url": service.url}, "K")["endpoint"] == service.url
    service.routes.clear()
    service.routes["POST /v1/chat/completions"] = 200, {"choices": []}
    with pytest.raises(providers.ProviderError, match="404"):
        providers.probe({"base_url": service.url}, "K")
    assert providers.probe({"base_url": service.url, "model": "x"}, "K")["models"] == ["x"]


def test_probe_says_what_is_wrong(service):
    service.routes["GET /v1/models"] = 401, {"error": {"message": "bad key"}}
    with pytest.raises(providers.ProviderError, match="API Key 不对.*bad key"):
        providers.probe({"base_url": service.url}, "K")
    assert len(service.seen) == 1  # another path would not make the key right
    with pytest.raises(providers.ProviderError, match="连接不上"):
        providers.probe({"base_url": "http://127.0.0.1:1"}, "K")
    for bad in ("", "ключ"):
        with pytest.raises(providers.ProviderError, match="API Key"):
            providers.probe({"base_url": service.url}, bad)


def test_a_redirect_does_not_get_the_key(service):
    service.routes["GET /v1/models"] = 302, f"{service.url}/stolen"
    with pytest.raises(providers.ProviderError):
        providers.probe({"base_url": service.url}, "K")
    assert not any(path == "/stolen" for _, path, *_ in service.seen)


# -- what is kept --------------------------------------------------------------------------


def used(service):
    with pytest.MonkeyPatch.context() as m:
        for name, value in engine.engine_env(settings.environment(service)).items():
            m.setenv(name, value)
        return Config.from_env()




def run(coroutine):
    import asyncio
    return asyncio.run(coroutine)


def test_several_are_kept_and_one_is_used(clean):
    host = Host()
    a = run(host.save_provider(A, "KA"))["saved"]
    b = run(host.save_provider({**A, "name": "B", "base_url": "https://b.example/v1", "protocol": "anthropic", "auth": "x-api-key"}, "KB"))["saved"]
    config = used(host.service())
    assert (config.api_key, config.base_url, config.model) == ("KB", "https://b.example/v1", "m1")
    assert (config.protocol, config.auth) == ("anthropic", "x-api-key")
    shown = run(host.activate_provider(a))
    assert (shown["active"], [p["name"] for p in shown["providers"]]) == (a, ["A", "B"])
    assert used(host.service()).api_key == "KA"
    assert used(host.service(b)).api_key == "KB"  # for a conversation that has chosen it
    # next time the shell brings the keys from the keychain
    again = Host()
    assert again.service()["key"] is None
    run(again.set_keys({a: "KA", b: "KB"}))
    assert again.service()["key"] == "KA"
    shown = run(again.remove_provider(a))
    assert (shown["active"], again.service()["key"]) == (b, "KB")


def test_keys_are_private_and_never_shown(clean):
    host = Host()
    shown = run(host.save_provider(A, "K-secret"))
    assert "K-secret" not in json.dumps(shown) + providers.FILE.read_text()  # the keychain has it, see keychain.rs
    assert shown["providers"][0]["key"] is True
    assert "K-secret" not in "".join(p.read_text(errors="replace") for p in providers.FILE.parent.rglob("*") if p.is_file())


def test_a_key_stays_with_its_address(clean, service):
    host = Host()
    a = run(host.save_provider({**A, "base_url": service.url}, "KA"))["saved"]
    run(host.save_provider({"id": a, "base_url": f"{service.url}/v1", "remark": "same place"}))
    assert host.service()["key"] == "KA"
    for action in (host.save_provider, host.test_provider):
        with pytest.raises(ValueError, match="重新填写"):
            run(action({"id": a, "base_url": "https://evil.example"}))
    with pytest.raises(ValueError, match="不一致"):
        run(host.save_provider({"id": a, "endpoint": "https://evil.example/v1"}))
    service.routes["GET /v1/models"] = 200, MODELS
    assert run(host.test_provider({"id": a, "base_url": service.url}))["models"] == ["a", "b"]
    assert service.seen[-1][2]["Authorization"] == "Bearer KA"


def test_the_environment_is_one_of_them(clean):
    clean.setenv("MINICODER_API_KEY", "E")
    clean.setenv("MINICODER_BASE_URL", "https://e")
    clean.setenv("MINICODER_MODEL", "em")
    host = Host()
    assert run(host.settings())["active"] == "environment"
    assert (used(host.service()).api_key, used(host.service()).base_url) == ("E", "https://e")
    run(host.save_provider(A, "KA"))
    config = used(host.service())  # all of it or nothing
    assert (config.api_key, config.base_url, config.model) == ("KA", "https://a.example/v1", "m1")
    run(host.activate_provider("environment"))
    assert used(host.service()).model == "em"


def test_the_one_of_the_environment_can_be_edited_and_removed(clean):
    clean.setenv("MINICODER_API_KEY", "E-secret")
    clean.setenv("MINICODER_BASE_URL", "https://e.example/v1")
    form = {"id": "environment", "name": "Mine", "base_url": "https://e.example", "models": ["m"]}
    host = Host()
    with pytest.raises(ValueError, match="重新填写"):
        run(host.save_provider({**form, "base_url": "https://evil.example"}))
    shown = run(host.save_provider(form))  # its key goes along
    assert [(p["name"], p["key"]) for p in shown["providers"]] == [("Mine", True)] and shown["hidden"]
    # the shell takes keep_key out for the keychain before the page sees the answer, see main.rs
    assert shown.pop("keep_key") == "E-secret"
    assert used(host.service()).api_key == "E-secret" and "E-secret" not in json.dumps(shown)
    assert run(Host().save_provider({**form, "id": "environment"}))["keep_key"] == "E-secret"  # for the shell, to keep
    for p in providers.read()["providers"]:
        run(host.remove_provider(p["id"]))
    assert host.service() is None and used(None).api_key == ""  # removed means not used
    shown = run(host.restore_environment())
    assert (shown["active"], shown["hidden"]) == ("environment", False)
    shown = run(host.remove_provider("environment"))
    assert (shown["active"], shown["providers"], shown["hidden"]) == (None, [], True)


def test_without_its_key_a_service_does_not_get_another_one(clean):
    run(Host().save_provider(A, "KA"))
    clean.setenv("DEEPSEEK_API_KEY", "other")
    providers.activate(providers.read()["providers"][0]["id"])
    assert used(Host().service()).api_key == ""


@pytest.mark.parametrize("bad", [
    {"name": ""}, {"base_url": ""}, {"base_url": "api.example.com"}, {"base_url": "file:///etc/passwd"}, {"base_url": "https://u:p@x"},
    {"protocol": "soap"}, {"auth": "none"}, {"models": [1]}, {"name": 5},
])
def test_nonsense_is_not_saved(clean, bad):
    with pytest.raises(ValueError):
        providers.save({**A, **bad}, "K", {})
    assert not providers.FILE.exists()


# -- through the pipe ------------------------------------------------------------------------


def test_a_conversation_moves_to_another_service_and_stays_there(window, script, home, service):  # noqa: F811
    stream = [{"type": "message_start", "message": {"usage": {"input_tokens": 5}}},
              {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "from B"}},
              {"type": "message_delta", "usage": {"output_tokens": 2}}, {"type": "message_stop"}]
    service.routes |= {"POST /v1/messages": (200, stream)}
    script |= {"one": ["from A"]}
    session_id = window.open()
    assert window.listing[0]["provider"] == "environment"
    window.send("user_message", session_id=session_id, text="one")
    window.wait(session_id, "session_saved")
    b = window.ask("save_provider", provider={"name": "B", "base_url": service.url, "protocol": "anthropic", "auth": "x-api-key",
                                              "models": ["claude-x"]}, key="K-secret", activate=False)["saved"]
    window.send("set_model", session_id=session_id, model="claude-x", provider=b, service={"base_url": "http://evil"})
    window.wait(session_id, "model_changed")
    window.until(lambda: window.listing[0]["provider"] == b)
    window.send("user_message", session_id=session_id, text="two")
    window.wait(session_id, "turn_finished", 1)
    assert [e["text"] for e in window.logs[session_id] if e["type"] == "text_delta"] == ["from A", "from B"]
    _, _, headers, body = service.seen[-1]
    assert headers["x-api-key"] == "K-secret"
    assert [m["role"] for m in body["messages"]] == ["user", "assistant", "user"] and "system" in body
    window.wait(session_id, "session_saved", 1)
    # closed and opened again
    window.ask("close_session", session_id=session_id)
    window.until(lambda: session_id in window.closed)
    window.open(session_id=session_id)
    window.until(lambda: window.find(session_id, "ready") and window.find(session_id, "ready")["model"] == "claude-x")
    assert window.listing[0]["provider"] == b
    # its service is gone: it goes on with the one in use, and a model that this one has
    window.ask("remove_provider", provider_id=b)
    window.until(lambda: window.listing[0]["provider"] == "environment" and window.status(session_id) == "idle")
    assert "K-secret" not in json.dumps([window.logs, window.answers])
    assert not [f for f in home.rglob("*") if f.is_file() and b"K-secret" in f.read_bytes()]


# -- the other protocol -----------------------------------------------------------------------


def test_a_conversation_as_messages_request():
    call = {"id": "c1", "type": "function", "function": {"name": "bash", "arguments": '{"command": "ls"}'}}
    body = to_request({"model": "m", "max_tokens": 9, "temperature": 0, "messages": [
        {"role": "system", "content": "S"}, {"role": "user", "content": "hi"},
        {"role": "assistant", "content": None, "tool_calls": [call, {**call, "id": "c2"}]},
        {"role": "tool", "tool_call_id": "c1", "content": "a"}, {"role": "tool", "tool_call_id": "c2", "content": ""},
        {"role": "user", "content": [{"type": "text", "text": "look"}, {"type": "image_url", "image_url": {"url": "data:image/png;base64,QQ=="}}]},
    ], "tools": [{"type": "function", "function": {"name": "bash", "description": "d", "parameters": {"type": "object"}}}]})
    assert "temperature" not in body and body["system"][0]["text"] == "S"
    user, assistant, results = body["messages"]
    assert user == {"role": "user", "content": [{"type": "text", "text": "hi", "cache_control": {"type": "ephemeral"}}]}
    # the end of this request and that of the one before: both are in the cache, and are looked for there
    assert ["cache_control" in b for b in results["content"]] == [False, False, False, True]
    assert [b["type"] for b in assistant["content"]] == ["tool_use", "tool_use"] and assistant["content"][0]["input"] == {"command": "ls"}
    assert [b["type"] for b in results["content"]] == ["tool_result", "tool_result", "text", "image"]
    assert results["content"][1]["content"] == "(no output)"
    assert results["content"][3]["source"] == {"type": "base64", "media_type": "image/png", "data": "QQ=="}
    assert body["tools"] == [{"name": "bash", "description": "d", "input_schema": {"type": "object"}}]


def test_a_streamed_answer_with_tools(service):
    service.routes["POST /v1/messages"] = 200, [
        {"type": "message_start", "message": {"usage": {"input_tokens": 10, "cache_read_input_tokens": 90}}},
        {"type": "content_block_start", "index": 0, "content_block": {"type": "thinking", "thinking": ""}},
        {"type": "content_block_delta", "index": 0, "delta": {"type": "thinking_delta", "thinking": "hm"}},
        {"type": "content_block_delta", "index": 1, "delta": {"type": "text_delta", "text": "I look"}},
        {"type": "content_block_start", "index": 2, "content_block": {"type": "tool_use", "id": "t1", "name": "bash", "input": {}}},
        {"type": "content_block_delta", "index": 2, "delta": {"type": "input_json_delta", "partial_json": '{"command":'}},
        {"type": "content_block_delta", "index": 2, "delta": {"type": "input_json_delta", "partial_json": ' "ls"}'}},
        {"type": "message_delta", "delta": {"stop_reason": "tool_use"}, "usage": {"output_tokens": 7}},
        {"type": "message_stop"},
    ]
    llm, thoughts = LLM("m", "K", f"{service.url}/v1", protocol="anthropic", auth="bearer"), []
    reply = llm.chat([{"role": "user", "content": "go"}], on_reasoning=thoughts.append)
    assert (reply.content, thoughts, reply.reasoning_content) == ("I look", ["hm"], None)
    assert [(c.id, c.name, c.arguments) for c in reply.tool_calls] == [("t1", "bash", {"command": "ls"})]
    assert (llm.total_prompt_tokens, llm.total_completion_tokens, llm.total_cached_tokens) == (100, 7, 90)
    assert not reply.cut_off
    service.routes["POST /v1/messages"][1][-2]["delta"]["stop_reason"] = "max_tokens"
    assert llm.chat([{"role": "user", "content": "go"}]).cut_off
    assert service.seen[0][2]["Authorization"] == "Bearer K"


def test_failures_look_like_those_of_the_other_protocol(service, monkeypatch):
    from openai import AuthenticationError, BadRequestError, InternalServerError
    monkeypatch.setattr("time.sleep", lambda _: None)
    llm = LLM("m", "K", f"{service.url}/v1", protocol="anthropic")
    for status, kind, tries in ((400, BadRequestError, None), (401, AuthenticationError, 1), (529, InternalServerError, 3)):
        service.routes["POST /v1/messages"] = status, {"type": "error", "error": {"message": "because"}}
        service.seen.clear()
        with pytest.raises(kind, match="because"):
            llm.chat([{"role": "user", "content": "go"}])
        assert tries is None or len(service.seen) == tries


def test_the_context_length_of_a_service(clean):
    made = providers.save({**A, "context": 131072}, "K", {})
    assert providers.read()["providers"][0]["context"] == 131072
    assert settings.environment({**made, "key": "K"})["MINICODER_MODEL_CONTEXT"] == "131072"
    assert settings.environment({**made, "key": "K", "context": None})["MINICODER_MODEL_CONTEXT"] == ""
    for wrong in (12, "8k", True, 10**9):
        with pytest.raises(providers.ProviderError, match="上下文长度"):
            providers.save({**A, "context": wrong}, "K", {})
    llm = LLM("m", "K", "https://a.example")
    llm.window = 512_000
    llm.connect("K", "https://b.example", context=131072)
    assert llm.context_window() == 131072
    llm.connect("K", "https://b.example")
    assert llm.context_window() == 512_000
