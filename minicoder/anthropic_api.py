"""Anthropic's Messages API behind the interface of the OpenAI client.

llm.py was written for chat completions, like most services offer them. Retries,
the budget, pictures and streaming all sit on top of one call,
`client.chat.completions.create(**params)`. So the other protocol is translated
below that call: requests on their way out, the event stream on its way back,
and failures into the exceptions of the openai package, which llm.py knows.

What is different over there:
- the system prompt is a field of its own, not a message
- results of tools are part of a user message, all those of one reply together
- roles have to alternate, so neighbouring messages of one role are joined
- `max_tokens` is required, and newer models reject `temperature`
- the thinking comes in signed blocks, which the next request has to bring back, see LLM._with_thoughts()
- only what stands before a mark is cached, so the request has to bring marks along
"""

import contextlib
import json
import socket
from types import SimpleNamespace as Chunk

from openai import (
    APIConnectionError,
    APIError,
    APIStatusError,
    APITimeoutError,
    AuthenticationError,
    BadRequestError,
    InternalServerError,
    NotFoundError,
    PermissionDeniedError,
    RateLimitError,
)

try:  # the one that openai brings along: not the same in all its versions
    import httpx2 as httpx
except ImportError:
    import httpx

VERSION = "2023-06-01"
_ERRORS = {400: BadRequestError, 401: AuthenticationError, 403: PermissionDeniedError, 404: NotFoundError, 429: RateLimitError}
_CACHED = {"cache_control": {"type": "ephemeral"}}


def auth_headers(api_key: str, protocol: str, auth: str) -> dict[str, str]:
    """How a service wants to see the key, also for /models."""
    headers = {"x-api-key": api_key} if auth == "x-api-key" else {"Authorization": f"Bearer {api_key}"}
    return headers | ({"anthropic-version": VERSION} if protocol == "anthropic" else {})


class AnthropicClient:
    def __init__(self, api_key: str, base_url: str, auth: str = "x-api-key", *, timeout=None, limits=None):
        self.base_url = base_url.rstrip("/")  # ends with /v1
        self._http = httpx.Client(
            headers=auth_headers(api_key, "anthropic", auth),
            timeout=timeout or httpx.Timeout(45.0, connect=15.0, write=30.0, pool=15.0),
            limits=limits or httpx.Limits(max_connections=20, max_keepalive_connections=10, keepalive_expiry=10.0),
        )
        self.chat = Chunk(completions=self)

    def close(self) -> None:
        transport = getattr(self._http, "_transport", None)
        pool = getattr(transport, "_pool", None)
        for conn in list(getattr(pool, "_connections", ()) or ()):
            inner = getattr(conn, "_connection", None)
            stream = getattr(inner, "_network_stream", None) or getattr(conn, "_network_stream", None)
            sock = getattr(stream, "_sock", None)
            if sock is not None:
                with contextlib.suppress(OSError):
                    sock.shutdown(socket.SHUT_RDWR)
                with contextlib.suppress(OSError):
                    sock.close()
        with contextlib.suppress(Exception):
            self._http.close()

    def create(self, **params):
        request = self._http.build_request("POST", f"{self.base_url}/messages", json=to_request(params))
        try:
            response = self._http.send(request, stream=True)
            if response.status_code != 200:
                response.read()
                raise _error(response)
        except httpx.TimeoutException as e:
            raise APITimeoutError(request=request) from e
        except httpx.HTTPError as e:
            raise APIConnectionError(message=str(e) or type(e).__name__, request=request) from e
        return _chunks(response)


def _error(response: httpx.Response) -> APIStatusError:
    try:
        body = response.json()
        message = body["error"]["message"]
    except (ValueError, KeyError, TypeError):
        body, message = None, response.text[:300]
    kind = _ERRORS.get(response.status_code) or (InternalServerError if response.status_code >= 500 else APIStatusError)
    return kind(f"Error code: {response.status_code} - {message}", response=response, body=body)


# -- the request ---------------------------------------------------------------------


def to_request(params: dict) -> dict:
    """The parameters of a chat completion as a Messages request."""
    system, messages = [], []
    for m in params["messages"]:
        if m["role"] == "system":
            system.append(m["content"])
            continue
        role, blocks = _blocks(m)
        if messages and messages[-1]["role"] == role:
            messages[-1]["content"] += blocks
        elif blocks:
            messages.append({"role": role, "content": blocks})
    # What is sent now is the beginning of the next request. The mark before the last one is
    # where the last request ended: the service looks for it only so many blocks back
    for m in [m for m in messages if m["role"] == "user"][-2:]:
        m["content"][-1] = {**m["content"][-1], **_CACHED}
    request = {"model": params["model"], "max_tokens": params.get("max_tokens") or 4096, "messages": messages, "stream": True}
    if system:
        # the same in every round, like the tools before it, so it pays to have it cached
        request["system"] = [{"type": "text", "text": "\n\n".join(system), **_CACHED}]
    request |= {name: params[name] for name in ("thinking", "output_config") if name in params}
    if params.get("tools"):
        # a tool that the service runs itself, like web_search_20250305, goes as it is
        request["tools"] = [{"name": t["function"]["name"], "description": t["function"].get("description", ""),
                             "input_schema": t["function"]["parameters"]} if t.get("type") == "function" else t
                            for t in params["tools"]]
    return request


def _blocks(message: dict) -> tuple[str, list[dict]]:
    content = message.get("content")
    if message["role"] == "tool":
        return "user", [{"type": "tool_result", "tool_use_id": message["tool_call_id"], "content": _parts(content) or "(no output)"}]
    blocks, done = [], 0
    for thought in message.get("thinking_blocks") or ():  # signed, so they go back as they came and where they stood
        blocks += [*_parts((content or "")[done:thought["at"]]), thought["block"]]
        done = thought["at"]
    blocks += _parts(content[done:] if done else content)
    for call in message.get("tool_calls") or []:
        try:
            arguments = json.loads(call["function"]["arguments"] or "{}")
        except ValueError:
            arguments = {}
        blocks.append({"type": "tool_use", "id": call["id"], "name": call["function"]["name"], "input": arguments})
    return message["role"], blocks


def _parts(content) -> list[dict]:
    """Text must not be empty or blank there."""
    if isinstance(content, str) or content is None:
        return [{"type": "text", "text": content}] if content and content.strip() else []
    out = []
    for part in content:
        if part["type"] == "image_url":
            head, data = part["image_url"]["url"].split(",", 1)
            out.append({"type": "image", "source": {
                "type": "base64", "media_type": head.removeprefix("data:").removesuffix(";base64"), "data": data}})
        elif part["text"].strip():
            out.append({"type": "text", "text": part["text"]})
    return out


# -- the answer ----------------------------------------------------------------------


def _chunks(response: httpx.Response):
    """Server-sent events as the chunks of a chat completion."""
    prompt = completion = 0
    cached = finish = thought = None
    ended = False
    searching: dict[int, dict] = {}  # index -> a server_tool_use block that is being written
    queries: dict[str, str] = {}  # its id -> what it searched for
    try:
        for line in response.iter_lines():
            if not line.startswith("data:"):
                continue
            event = json.loads(line[5:])
            kind = event.get("type")
            if kind == "message_start":
                usage = event["message"].get("usage") or {}
                prompt = sum(usage.get(k) or 0 for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
                cached = usage.get("cache_read_input_tokens")
            elif kind == "content_block_start" and event["content_block"]["type"] == "tool_use":
                block = event["content_block"]
                yield _delta(tool_calls=[Chunk(index=event["index"], id=block["id"], function=Chunk(name=block["name"], arguments=""))])
            elif kind == "content_block_start" and event["content_block"]["type"] in ("thinking", "redacted_thinking"):
                thought = dict(event["content_block"])
            elif kind == "content_block_start" and event["content_block"]["type"] == "server_tool_use":
                block = event["content_block"]
                searching[event["index"]] = {"id": block.get("id", ""), "input": "", "query": (block.get("input") or {}).get("query")}
            elif kind == "content_block_start" and event["content_block"]["type"] == "web_search_tool_result":
                block = event["content_block"]
                results = block.get("content") if isinstance(block.get("content"), list) else []
                yield _delta(server_search={
                    "id": block.get("tool_use_id") or f"search{event['index']}",
                    "queries": [q] if (q := queries.get(block.get("tool_use_id"))) else [],
                    "sources": [{"title": r.get("title") or r["url"], "url": r["url"]}
                                for r in results if isinstance(r, dict) and isinstance(r.get("url"), str)][:8]})
            elif kind == "content_block_stop" and event.get("index") in searching:
                done = searching.pop(event["index"])
                try:
                    query = done["query"] or json.loads(done["input"] or "{}").get("query")
                except (ValueError, AttributeError):
                    query = None
                if isinstance(query, str):
                    queries[done["id"]] = query
            elif kind == "content_block_stop" and thought is not None:
                yield _delta(thinking_block=thought)
                thought = None
            elif kind == "content_block_delta":
                delta = event["delta"]
                if delta["type"] == "text_delta":
                    yield _delta(content=delta["text"])
                elif delta["type"] == "thinking_delta":
                    # `reasoning`: to be shown. What is sent back is the block
                    yield _delta(reasoning=delta["thinking"])
                    if thought is not None:
                        thought["thinking"] = thought.get("thinking", "") + delta["thinking"]
                elif delta["type"] == "signature_delta" and thought is not None:
                    thought["signature"] = thought.get("signature", "") + delta["signature"]
                elif delta["type"] == "input_json_delta" and event["index"] in searching:
                    searching[event["index"]]["input"] += delta["partial_json"]
                elif delta["type"] == "input_json_delta":
                    yield _delta(tool_calls=[Chunk(index=event["index"], id=None, function=Chunk(name=None, arguments=delta["partial_json"]))])
            elif kind == "message_delta":
                usage = event.get("usage") or {}
                completion = usage.get("output_tokens") or completion
                prompt = prompt or usage.get("input_tokens") or 0
                finish = (event.get("delta") or {}).get("stop_reason") or finish
            elif kind == "message_stop":
                ended = True
            elif kind == "error":
                problem = event.get("error") or {}
                error = APIError(problem.get("message") or "the stream failed", request=response.request, body=problem)
                error.status_code = 529  # overloaded, or something else on their side: worth another try
                raise error
    except httpx.HTTPError as e:
        raise APIConnectionError(message=str(e) or type(e).__name__, request=response.request) from e
    finally:
        response.close()
    if not ended:
        raise APIConnectionError(message="the stream ended early", request=response.request)
    if finish in ("max_tokens", "model_context_window_exceeded"):
        yield _delta(finish="length")
    yield Chunk(choices=[], usage=Chunk(prompt_tokens=prompt, completion_tokens=completion, prompt_cache_hit_tokens=cached))


def _delta(content=None, reasoning=None, tool_calls=None, finish=None, thinking_block=None, server_search=None):
    return Chunk(usage=None, choices=[Chunk(finish_reason=finish, delta=Chunk(
        content=content, reasoning=reasoning, reasoning_content=None, tool_calls=tool_calls, thinking_block=thinking_block,
        server_search=server_search))])
