"""Chat completions, as OpenAI and most other services offer them, over plain HTTP.

The openai package did this before. It knows every part of that API, and importing it took 24 MB and
0.3 seconds in the process of each conversation. We need one call of it, streamed.

`Client` also carries the other protocol: anthropic_api.py translates the request and the answer.
"""

import json
from types import SimpleNamespace as Chunk

import httpx2 as httpx

from .errors import APIConnectionError, APIError, APITimeoutError, of_response

VERSION = "2023-06-01"  # of the Anthropic API
OPENAI = "https://api.openai.com/v1"


def auth_headers(api_key: str, protocol: str, auth: str) -> dict[str, str]:
    """How a service wants to see the key, also for /models."""
    headers = {"x-api-key": api_key} if auth == "x-api-key" else {"Authorization": f"Bearer {api_key}"}
    return headers | ({"anthropic-version": VERSION} if protocol == "anthropic" else {})


class Client:
    """`client.chat.completions.create(**params)` gives the chunks of a reply. Raises what errors.py has."""

    path, protocol = "/chat/completions", "openai"

    def __init__(self, api_key: str, base_url: str = OPENAI, auth: str = "bearer", *, http: httpx.Client | None = None, **options):
        self.base_url = base_url.rstrip("/")
        self._http = http or httpx.Client(**options)  # options: timeout, limits
        self._headers = auth_headers(api_key, self.protocol, auth) | {"User-Agent": "pocket-harness"}
        self.chat = Chunk(completions=self)

    def close(self) -> None:
        self._http.close()

    def body(self, params: dict) -> dict:
        return {k: v for k, v in params.items() if k != "extra_body"} | (params.get("extra_body") or {})

    def chunks(self, response):
        return chunks(response)

    def create(self, **params):
        request = self._http.build_request("POST", self.base_url + self.path, json=self.body(params), headers=self._headers)
        try:
            response = self._http.send(request, stream=True)
            if response.status_code != 200:
                response.read()
                raise of_response(response)
        except httpx.HTTPError as e:
            raise lost(e, request) from e
        return self.chunks(response)


def lost(e: Exception, request) -> APIConnectionError:
    if isinstance(e, httpx.TimeoutException):
        return APITimeoutError(request=request)  # its own text is about a socket, and the user reads this one
    return APIConnectionError(f"Connection error: {e or type(e).__name__}", request)


def events(response, done: list | None = None):
    """The data of server-sent events. What ends the connection early is an APIConnectionError.
    done: gets something once the service has said that this was all."""
    try:
        for line in response.iter_lines():  # to its end, or the connection could not be used again
            if not line.startswith("data:") or not (text := line[5:].strip()):
                continue
            if text != "[DONE]":
                yield json.loads(text)
            elif done is not None:
                done.append(text)
    except httpx.HTTPError as e:
        raise lost(e, response.request) from e
    except ValueError as e:
        raise APIConnectionError(f"the stream is damaged: {e}", response.request) from e
    finally:
        response.close()


def chunks(response):
    """As objects, since llm.py also reads those of litellm. What only some services send stays as it came: dicts."""
    stream = events(response, ended := [])
    try:
        for event in stream:
            if not isinstance(event, dict):
                continue
            if problem := event.get("error"):
                message = problem.get("message") if isinstance(problem, dict) else problem
                error = APIError(str(message or "the stream failed"), response.request, problem)
                code = problem.get("code") if isinstance(problem, dict) else None
                error.status_code = code if isinstance(code, int) else None  # 500 and above: worth another try
                raise error
            usage = event.get("usage")
            if usage or any(c.get("finish_reason") for c in event.get("choices") or ()):
                ended.append(True)
            if usage:
                details = usage.get("prompt_tokens_details")
                usage = Chunk(**{**usage, "prompt_tokens_details": Chunk(**details) if isinstance(details, dict) else None})
            yield Chunk(usage=usage, model=event.get("model"), system_fingerprint=event.get("system_fingerprint"), choices=[Chunk(finish_reason=c.get("finish_reason"), delta=_delta(c.get("delta") or {}))
                                              for c in event.get("choices") or ()])
    finally:
        stream.close()
    if not ended:  # a relay that gives up closes the connection in good order: half an answer would pass for all of it
        raise APIConnectionError("the stream ended early", response.request)


def _delta(delta: dict) -> Chunk:
    calls = []
    for i, call in enumerate(delta.get("tool_calls") or ()):
        function = call.get("function") or {}
        index = call.get("index")
        calls.append(Chunk(index=i if index is None else index, id=call.get("id"), extra_content=call.get("extra_content"),
                           function=Chunk(name=function.get("name"), arguments=function.get("arguments"))))
    return Chunk(**{"content": None, **delta, "tool_calls": calls})
