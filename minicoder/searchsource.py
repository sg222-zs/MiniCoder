"""Which web search the model service brings along, found out once and remembered.

Most harnesses search with what the service of their model offers, and so do we,
in this order:

    api      a search API of the service, with the key of the model: DeepSeek's
             /v1/tools/search. It becomes the backend of the web_search tool, so
             its results stay in the conversation like those of any tool
    server   a tool that the service runs itself while it answers: DeepSeek's
             deepseek_web_search, Anthropic's web_search_20250305. Free of a key,
             but DeepSeek keeps what it found only for that one request (its docs:
             "only the answer text" goes on), so it comes second
    none     neither: the model reads pages it knows with web_fetch

A relay may offer none of them, even for a model that has them at the source, and
some drop an unknown tool without a word. So nothing is assumed from a name: each
is tried, once, when a service is first used, and the answer is kept in

    ~/.minicoder/search.json    {"host": {"api": true, ...}, "host model": {"server": true, ...}}

The API belongs to the address, the server tool to the model. Trying the API costs
one search; trying the server tool one short answer with a search in it, some
thousand tokens.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

from .limits import key_of, read_json, write_json

FILE = Path.home() / ".minicoder" / "search.json"
API, SERVER, NONE = "api", "server", "none"
ASK_AGAIN = 30 * 86400  # seconds. A service may add one
TIMEOUT = 90  # a search inside an answer takes a while
# what is declared in a request for each protocol, see llm.py
SERVER_TOOLS = {
    "openai": {"type": "deepseek_web_search"},
    "anthropic": {"type": "web_search_20250305", "name": "web_search", "max_uses": 5},
}
QUESTION = ("Use web search to find the title of the page https://www.python.org/ "
            "and answer with the title only. You must search; do not answer from memory.")


def origin(endpoint: str) -> str:
    parts = urlsplit(endpoint)
    return f"{parts.scheme}://{parts.netloc}"


def recall(endpoint: str, model: str) -> str | None:
    """What has been found out: api, server or none. None if it has not been tried yet."""
    known = read_json(FILE)
    api, server = _fresh(known.get(key_of(endpoint, ""))), _fresh(known.get(key_of(endpoint, model)))
    if api is None or server is None:
        return API if api and api.get(API) else None
    return API if api.get(API) else SERVER if server.get(SERVER) else NONE


def remember(endpoint: str, model: str, *, api: bool | None = None, server: bool | None = None) -> None:
    known, now = read_json(FILE), int(time.time())
    if api is not None:
        known[key_of(endpoint, "")] = {API: api, "checked": now}
    if server is not None:
        known[key_of(endpoint, model)] = {SERVER: server, "checked": now}
    write_json(FILE, known)


def forget(endpoint: str, model: str) -> None:
    known = read_json(FILE)
    for key in (key_of(endpoint, ""), key_of(endpoint, model)):
        known.pop(key, None)
    write_json(FILE, known)


def _fresh(entry) -> dict | None:
    if not isinstance(entry, dict) or not isinstance(entry.get("checked"), (int, float)):
        return None
    return entry if time.time() - entry["checked"] <= ASK_AGAIN else None


def probe(endpoint: str, protocol: str, auth: str, key: str, model: str) -> str | None:
    """Try them in order and remember the answers. Never raises. None: the service could
    not be reached, or was busy, so nothing is known and nothing is remembered."""
    api = _has_api(endpoint, key)
    server = None if api is not False else _has_server(endpoint, protocol, auth, key, model)
    remember(endpoint, model, api=api, server=server)
    if api:
        return API
    return None if api is None or server is None else SERVER if server else NONE


def _has_api(endpoint: str, key: str) -> bool | None:
    from .websearch import SearchError, deepseek
    try:
        return bool(deepseek("Python", 1, key, origin(endpoint)))
    except SearchError as e:
        # it answered that there is none (404, 401 and so on), or it could not say
        return False if e.status is not None and 400 <= e.status < 500 and e.status not in (408, 429) else None


def _has_server(endpoint: str, protocol: str, auth: str, key: str, model: str) -> bool | None:
    from .anthropic_api import VERSION, auth_headers
    if protocol == "anthropic":
        body = {"model": model, "max_tokens": 1024, "tools": [SERVER_TOOLS["anthropic"] | {"max_uses": 1}],
                "messages": [{"role": "user", "content": QUESTION}]}
        headers = auth_headers(key, "anthropic", auth) | {"anthropic-version": VERSION}
        reply = _post(f"{endpoint.rstrip('/')}/messages", body, headers)
        if reply is None:
            return None
        blocks = reply.get("content") if isinstance(reply, dict) else None
        return any(isinstance(b, dict) and b.get("type") == "server_tool_use" for b in blocks or ())
    body = {"model": model, "max_tokens": 1024, "tools": [SERVER_TOOLS["openai"]],
            "messages": [{"role": "user", "content": QUESTION}]}
    reply = _post(f"{endpoint.rstrip('/')}/chat/completions", body, auth_headers(key, "openai", auth))
    if reply is None:
        return None
    try:
        message, usage = reply["choices"][0]["message"], reply.get("usage") or {}
    except (KeyError, IndexError, TypeError):
        return False
    used = (usage.get("server_tool_use") or {}).get("tool_search") if isinstance(usage, dict) else None
    return bool(message.get("server_tool_calls") or used)


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None  # the key is for this address


def _post(url: str, body: dict, headers: dict) -> dict | None:
    """{} if it refused the request, None if it could not be asked."""
    request = urllib.request.Request(url, json.dumps(body).encode(), {**headers, "Content-Type": "application/json"})
    try:
        with urllib.request.build_opener(_NoRedirects).open(request, timeout=TIMEOUT) as response:
            return json.loads(response.read(5_000_000))
    except urllib.error.HTTPError as e:
        return None if e.code in (408, 429) or e.code >= 500 else {}
    except ValueError:
        return {}
    except OSError:
        return None
