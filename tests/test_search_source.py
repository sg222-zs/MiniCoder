"""The web search of the model service: found out once, then used, or the fallback."""

import asyncio
import http.server
import json
import threading
from types import SimpleNamespace as NS

import pytest
from openai import BadRequestError

from minicoder import searchsource, webpage, websearch
from minicoder.anthropic_api import _chunks, httpx, to_request
from minicoder.config import Config
from minicoder.host import providers, settings
from minicoder.host.sessions import Host
from minicoder.llm import LLM, purpose, search_note
from minicoder.prompt import NO_SEARCH, SEARCH, system_prompt
from minicoder.start import web_tools
from minicoder.tools.web_fetch import WebFetchTool
from minicoder.tools.web_search import WebSearchTool

from .conftest import REAL_PROBE


class Fake(http.server.BaseHTTPRequestHandler):
    """server.routes: {"POST /path": (status, body)}"""

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        self.server.seen.append((self.path, dict(self.headers), body))
        status, answer = self.server.routes.get(f"POST {self.path}", (404, {"error": {"message": "No endpoint"}}))
        self.send_response(status)
        self.end_headers()
        self.wfile.write(json.dumps(answer).encode())

    def log_message(self, *args):
        pass


@pytest.fixture
def service():
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Fake)
    server.routes, server.seen = {}, []
    server.url = f"http://127.0.0.1:{server.server_port}"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()


@pytest.fixture
def probe(monkeypatch):
    monkeypatch.setattr(searchsource, "probe", REAL_PROBE)
    return REAL_PROBE


RESULTS = {"results": [{"title": "Python", "url": "https://www.python.org/", "snippet": "short", "summary": "long, for a model"}]}
SEARCHED = {"choices": [{"message": {"role": "assistant", "content": "Welcome to Python.org", "server_tool_calls": [
    {"index": 0, "calls": [{"id": "s1", "type": "deepseek_web_search", "status": "completed"}]}]}}],
    "usage": {"server_tool_use": {"tool_search": 1}}}
PLAIN = {"choices": [{"message": {"role": "assistant", "content": "Welcome to Python.org"}}], "usage": {}}


# -- the search API --------------------------------------------------------------------------


def test_deepseek_search_api(service):
    service.routes["POST /v1/tools/search"] = (200, RESULTS)
    hits = websearch.deepseek("python", 3, "K", service.url)
    assert [(h.title, h.url, h.snippet) for h in hits] == [("Python", "https://www.python.org/", "long, for a model")]
    path, headers, body = service.seen[0]
    assert (path, headers["Authorization"], body) == ("/v1/tools/search", "Bearer K", {"query": "python", "count": 3})


def test_a_busy_search_is_tried_once_more(monkeypatch, service):
    monkeypatch.setattr(websearch.time, "sleep", lambda s: None)
    answers = iter([(429, {}), (200, RESULTS)])
    service.routes = type("Routes", (dict,), {"get": lambda self, key, default=None: next(answers)})()
    assert len(websearch.deepseek("python", 3, "K", service.url)) == 1
    service.routes = {"POST /v1/tools/search": (402, {})}
    with pytest.raises(websearch.SearchError, match="no balance"):
        websearch.deepseek("python", 3, "K", service.url)


# -- finding out, once ----------------------------------------------------------------------


def test_an_api_is_found_and_remembered(probe, service):
    service.routes["POST /v1/tools/search"] = (200, RESULTS)
    assert probe(service.url + "/v1", "openai", "bearer", "K", "m") == "api"
    assert len(service.seen) == 1  # the server tool was not tried: the API comes first
    assert searchsource.recall(service.url + "/v1", "m") == "api"
    assert searchsource.recall(service.url + "/v1", "other model") == "api"  # it belongs to the address


@pytest.mark.parametrize("protocol", ["openai", "anthropic"])
def test_a_server_tool_is_found_when_there_is_no_api(probe, service, protocol):
    if protocol == "openai":
        service.routes["POST /v1/chat/completions"] = (200, SEARCHED)
    else:
        service.routes["POST /v1/messages"] = (200, {"content": [
            {"type": "server_tool_use", "id": "s1", "name": "web_search", "input": {"query": "python"}},
            {"type": "web_search_tool_result", "tool_use_id": "s1", "content": []}, {"type": "text", "text": "Welcome"}]})
    assert probe(service.url + "/v1", protocol, "bearer", "K", "m") == "server"
    sent = service.seen[-1][2]
    assert sent["tools"] == [searchsource.SERVER_TOOLS[protocol] | ({"max_uses": 1} if protocol == "anthropic" else {})]
    assert searchsource.recall(service.url + "/v1", "m") == "server"
    assert searchsource.recall(service.url + "/v1", "other model") is None  # the tool belongs to the model


def test_a_relay_that_drops_the_tool_has_none(probe, service):
    service.routes["POST /v1/chat/completions"] = (200, PLAIN)  # 200, but it did not search
    assert probe(service.url + "/v1", "openai", "bearer", "K", "m") == "none"
    assert searchsource.recall(service.url + "/v1", "m") == "none"


def test_what_could_not_be_asked_is_not_remembered(probe, service):
    service.routes["POST /v1/tools/search"] = (503, {})
    assert probe(service.url + "/v1", "openai", "bearer", "K", "m") is None
    assert searchsource.recall(service.url + "/v1", "m") is None
    assert probe("http://127.0.0.1:9/v1", "openai", "bearer", "K", "m") is None  # nobody there


def test_a_refused_tool_is_none(probe, service):
    service.routes["POST /v1/messages"] = (400, {"error": {"message": "转换模式不支持 Anthropic 托管的工具类型"}})
    assert probe(service.url + "/v1", "anthropic", "x-api-key", "K", "m") == "none"


# -- the host finds out, the engine uses it ---------------------------------------------------


def run(coroutine):
    return asyncio.run(coroutine)


def test_the_first_use_finds_out_and_conversations_get_it(monkeypatch):
    monkeypatch.delenv("MINICODER_SEARCH_PROBE")
    asked = []

    def probe(endpoint, protocol, auth, key, model):
        asked.append((endpoint, protocol, model))
        searchsource.remember(endpoint, model, api=True)
        return "api"

    monkeypatch.setattr(searchsource, "probe", probe)
    host = Host()

    async def scenario():
        made = (await host.save_provider({"name": "DS", "base_url": "https://api.deepseek.com", "protocol": "openai", "auth": "bearer",
                                          "model": "deepseek-flash", "models": ["deepseek-flash"], "endpoint": "https://api.deepseek.com"},
                                         "K", activate=True))["saved"]
        await asyncio.gather(*host._probing.values())
        return made

    made = run(scenario())
    assert asked == [("https://api.deepseek.com", "openai", "deepseek-flash")]
    shown = next(p for p in run(host.settings())["providers"] if p["id"] == made)
    assert shown["search"] == "api"
    assert host._environment_for("s")["MINICODER_SEARCH_SOURCE"] == "api"


def test_checking_again_waits_for_the_answer(monkeypatch):
    monkeypatch.delenv("MINICODER_SEARCH_PROBE")
    answers = iter(["none", "server"])

    def probe(endpoint, protocol, auth, key, model):
        found = next(answers)
        searchsource.remember(endpoint, model, api=False, server=found == "server")
        return found

    monkeypatch.setattr(searchsource, "probe", probe)
    host = Host()
    made = run(host.save_provider({"name": "R", "base_url": "https://relay.test/v1", "protocol": "openai", "auth": "bearer",
                                   "model": "m", "models": ["m"], "endpoint": "https://relay.test/v1"}, "K", activate=False))["saved"]
    assert next(p for p in run(host.settings())["providers"] if p["id"] == made)["search"] is None  # not applied: not asked
    for expected in ("none", "server"):
        shown = run(host.detect_search(made))
        assert next(p for p in shown["providers"] if p["id"] == made)["search"] == expected


def used(**env) -> Config:
    with pytest.MonkeyPatch.context() as m:
        for name, value in env.items():
            m.setenv(name, value)
        return Config.from_env()


def test_the_engine_takes_what_was_found():
    base = {"MINICODER_WEB": "1", "MINICODER_API_KEY": "K", "MINICODER_BASE_URL": "https://api.deepseek.com/v1"}
    llm = LLM("m", "K", "https://api.deepseek.com/v1")
    tools = web_tools(used(**base, MINICODER_SEARCH_SOURCE="api"), llm=llm)
    assert [type(t) for t in tools] == [WebFetchTool, WebSearchTool] and llm.server_search is None
    tools = web_tools(used(**base, MINICODER_SEARCH_SOURCE="server"), llm=llm)
    assert [type(t) for t in tools] == [WebFetchTool] and llm.server_search == {"type": "deepseek_web_search"}
    llm = LLM("m", "K", "https://api.deepseek.com/v1")
    for source in ("none", ""):
        assert [type(t) for t in web_tools(used(**base, MINICODER_SEARCH_SOURCE=source), llm=llm)] == [WebFetchTool]
    assert llm.server_search is None
    # what the user has chosen wins
    assert [type(t) for t in web_tools(used(**base, MINICODER_SEARCH="off", MINICODER_SEARCH_SOURCE="api"), llm=llm)] == [WebFetchTool]


def test_auto_is_the_default_and_reaches_the_engine():
    assert settings.read()["search"] == "auto"
    assert used(**{k: v for k, v in settings.environment(None).items() if v}).search == "auto"
    settings.save({"search": "off"})
    assert settings.environment(None)["MINICODER_SEARCH"] == "off"


# -- the tool that the service runs itself ---------------------------------------------------


def chunk(usage=None, **delta):
    fields = {"content": None, "tool_calls": None, "reasoning_content": None} | delta
    return NS(usage=usage, choices=[NS(finish_reason=None, delta=NS(**fields))])


class Stream:
    """Behind a real LLM: what it was asked, and streams of chunks or errors to answer with."""

    def __init__(self, *answers):
        self.answers, self.seen = list(answers), []
        self.llm = LLM("deepseek-flash", "K", "https://api.deepseek.com/v1")
        self.llm.client = NS(base_url="https://api.deepseek.com/v1", chat=NS(completions=self))

    def create(self, **params):
        self.seen.append(json.loads(json.dumps(params, default=str)))
        answer = self.answers.pop(0)
        if isinstance(answer, str):
            raise BadRequestError(answer, response=httpx.Response(400, request=httpx.Request("POST", "http://x")), body=None)
        return iter(answer)


FN = [{"type": "function", "function": {"name": "read_file", "description": "", "parameters": {"type": "object", "properties": {}}}}]
STEP = {"index": 0, "reasoning_content": "", "calls": [{
    "index": 0, "id": "srv1", "type": "deepseek_web_search", "kind": "deep_search", "status": "completed",
    "action": {"type": "search", "queries": ["deepseek 1214"]},
    "sources": [{"type": "url", "url": "https://api-docs.deepseek.com/news/", "title": "News", "snippet": "x"}]}]}


def test_the_service_searches_and_the_page_and_the_history_hear_of_it():
    service = Stream([chunk(server_tool_calls=[STEP]), chunk(server_tool_calls=[STEP]), chunk(content="It is V4.1.")])
    service.llm.server_search = {"type": "deepseek_web_search"}
    heard = []
    service.llm.on_server_search = heard.append
    reply = service.llm.chat([{"role": "user", "content": "q"}], tools=FN)
    assert service.seen[0]["tools"] == [*FN, {"type": "deepseek_web_search"}]
    wanted = {"id": "srv1", "queries": ["deepseek 1214"], "sources": [{"title": "News", "url": "https://api-docs.deepseek.com/news/"}]}
    assert heard == [wanted] and reply.searches == [wanted]  # once, though it came twice
    message = reply.message
    assert message["searches"] == [wanted]
    # the service forgets what it found: the next request has a line about it, and no field it does not know
    sent = service.llm._with_thoughts([{"role": "user", "content": "q"}, message], "deepseek-flash")[1]
    assert "searches" not in sent
    assert sent["content"] == "It is V4.1.\n\n" + search_note([wanted])
    assert "deepseek 1214" in sent["content"] and "https://api-docs.deepseek.com/news/" in sent["content"]


def test_only_the_conversation_gets_the_tool():
    service = Stream([chunk(content="ok")])
    service.llm.server_search = {"type": "deepseek_web_search"}
    with purpose("review"):
        service.llm.chat([{"role": "user", "content": "q"}], tools=FN)
    assert service.seen[0]["tools"] == FN


def test_a_refused_tool_is_dropped_and_the_reply_comes_all_the_same():
    service = Stream("Unsupported tool type 'deepseek_web_search' in 'tools[1].type'", [chunk(content="ok")])
    service.llm.server_search = {"type": "deepseek_web_search"}
    lost = []
    service.llm.on_server_search_lost = lost.append
    assert service.llm.chat([{"role": "user", "content": "q"}], tools=FN).content == "ok"
    assert service.seen[1]["tools"] == FN and service.llm.server_search is None and len(lost) == 1


def test_another_refusal_is_not_blamed_on_the_tool():
    service = Stream("the image is damaged", "the image is damaged")  # the second: without stream_options
    service.llm.server_search = {"type": "deepseek_web_search"}
    with pytest.raises(BadRequestError):
        service.llm.chat([{"role": "user", "content": "q"}], tools=FN)
    assert service.llm.server_search is not None


def test_anthropic_server_search_goes_out_and_comes_back():
    sent = to_request({"model": "m", "messages": [{"role": "user", "content": "q"}],
                       "tools": [*FN, searchsource.SERVER_TOOLS["anthropic"]]})
    assert sent["tools"][1] == {"type": "web_search_20250305", "name": "web_search", "max_uses": 5}
    events = [{"type": "message_start", "message": {"usage": {"input_tokens": 10}}},
              {"type": "content_block_start", "index": 0, "content_block": {"type": "server_tool_use", "id": "s1", "name": "web_search", "input": {}}},
              {"type": "content_block_delta", "index": 0, "delta": {"type": "input_json_delta", "partial_json": '{"query": "py'}},
              {"type": "content_block_delta", "index": 0, "delta": {"type": "input_json_delta", "partial_json": 'thon"}'}},
              {"type": "content_block_stop", "index": 0},
              {"type": "content_block_start", "index": 1, "content_block": {"type": "web_search_tool_result", "tool_use_id": "s1", "content": [
                  {"type": "web_search_result", "url": "https://www.python.org/", "title": "Python", "encrypted_content": "x"}]}},
              {"type": "content_block_stop", "index": 1},
              {"type": "content_block_start", "index": 2, "content_block": {"type": "text", "text": ""}},
              {"type": "content_block_delta", "index": 2, "delta": {"type": "text_delta", "text": "Welcome"}},
              {"type": "content_block_stop", "index": 2},
              {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 3}}, {"type": "message_stop"}]
    body = "".join(f"data: {json.dumps(e)}\n\n" for e in events)
    model = LLM("m", "K", "https://api.anthropic.com/v1", protocol="anthropic")
    reply = model._drain(_chunks(httpx.Response(200, text=body, request=httpx.Request("POST", "http://x"))), None, None)
    assert reply.content == "Welcome" and reply.tool_calls == []  # the search is not a call of ours
    assert reply.searches == [{"id": "s1", "queries": ["python"], "sources": [{"title": "Python", "url": "https://www.python.org/"}]}]


# -- the fallback --------------------------------------------------------------------------


def test_without_search_the_model_is_told_so():
    plain = system_prompt([WebFetchTool()])
    assert NO_SEARCH in plain and SEARCH not in plain
    assert SEARCH in system_prompt([WebFetchTool(), WebSearchTool(lambda q, c: [])])
    assert SEARCH in system_prompt([WebFetchTool()], searching=True)  # the service searches by itself


def test_a_server_that_hangs_up_is_asked_again(monkeypatch):
    calls = []

    def get(url, parts, allow_private):
        calls.append(url)
        if len(calls) == 1:
            raise webpage._Dropped("request to x failed: SSLEOFError")
        return webpage.Page(url, "text/html", "utf-8", b"<p>hi</p>", False)

    monkeypatch.setattr(webpage, "_get", get)
    monkeypatch.setattr(webpage.time, "sleep", lambda s: None)
    assert webpage.fetch("https://example.com/").body == b"<p>hi</p>" and len(calls) == 2
    monkeypatch.setattr(webpage, "_get", lambda *a: (_ for _ in ()).throw(webpage.FetchError("HTTP 403 Forbidden")))
    with pytest.raises(webpage.FetchError, match="403"):
        webpage.fetch("https://example.com/")


def test_providers_file_has_no_search_secrets(monkeypatch):
    # what is found out is not secret, and has no key in it
    searchsource.remember("https://api.deepseek.com", "m", api=True)
    assert "K" not in searchsource.FILE.read_text() and providers.FILE != searchsource.FILE


def test_the_page_shows_searches_and_pages_the_service_opened():
    seen = []
    events = NS(emit=lambda kind, **fields: seen.append((kind, fields.get("name"), fields.get("arguments"))))
    from minicoder.start import show_search
    show_search(events, {"id": "a", "queries": ["q1", "q2"], "sources": [{"title": "T", "url": "https://t.example/"}]})
    show_search(events, {"id": "b", "queries": [], "sources": [{"title": "https://p.example/", "url": "https://p.example/"}]})
    assert seen == [("tool_started", "web_search", {"query": "q1 | q2", "by": "service"}), ("tool_finished", "web_search", None),
                    ("tool_started", "web_fetch", {"url": "https://p.example/", "by": "service"}), ("tool_finished", "web_fetch", None)]
