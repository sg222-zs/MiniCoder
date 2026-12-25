"""LLM provider layer - thin wrapper over OpenAI-compatible APIs.

Most providers (DeepSeek, Qwen, Kimi, GLM, Ollama, etc.) expose an
OpenAI-compatible endpoint, see openai_api.py; anthropic_api.py speaks the
other protocol. Switch provider by changing OPENAI_BASE_URL + OPENAI_API_KEY.

For providers that are NOT OpenAI-compatible (AWS Bedrock, Google Vertex,
etc.), use the LiteLLM backend which routes to 100+ providers through a
single unified interface. Set MINICODER_PROVIDER=litellm.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import socket
import threading
import time
from dataclasses import dataclass, field
from functools import cached_property
from types import SimpleNamespace

_REAL_SLEEP = time.sleep


def _llm_timeout():
    import httpx2 as httpx  # only when there is something to send: it takes 10 MB

    try:
        read = float(os.environ.get("MINICODER_LLM_TIMEOUT", ""))
        if read <= 0:
            read = 45.0
    except ValueError:
        read = 45.0
    return httpx.Timeout(read, connect=15.0, write=30.0, pool=15.0)


def _http_limits():
    import httpx2 as httpx

    # a new connection to DeepSeek took 0.9 to 1.6 seconds here, and a command or the user often takes longer than
    # 10. One that the service has closed meanwhile is not used again: httpcore looks before it sends
    return httpx.Limits(max_connections=20, max_keepalive_connections=10, keepalive_expiry=60.0)


def _close_http_sockets(http_client) -> None:
    transport = getattr(http_client, "_transport", None)
    pool = getattr(transport, "_pool", None)
    conns = getattr(pool, "_connections", None)
    if not isinstance(conns, (list, tuple, set)):
        return
    for conn in list(conns):
        inner = getattr(conn, "_connection", None)
        stream = getattr(inner, "_network_stream", None) or getattr(conn, "_network_stream", None)
        sock = getattr(stream, "_sock", None)
        if sock is not None:
            with contextlib.suppress(OSError):
                sock.shutdown(socket.SHUT_RDWR)
            with contextlib.suppress(OSError):
                sock.close()


def _http_of(client):
    return getattr(client, "_client", None) or getattr(client, "_http", None)


def _abort_client(client) -> None:
    _close_http_sockets(_http_of(client))
    close = getattr(client, "close", None)
    if close is not None:
        with contextlib.suppress(Exception):
            close()

from . import cachelog, effort, limits, vision
from .addresses import Restoring, restore, shorten
from .attachments import images, to_api
from .context import _approx_tokens, estimate_tokens
from .errors import APIConnectionError, APIError, APITimeoutError, BadRequestError, InternalServerError, RateLimitError
from .limits import ContextTooLong

_purpose = threading.local()
FULL_EFFORT = ("chat", "sub-agents", "side question", "summary")  # the calls around them need not think for minutes


@contextlib.contextmanager
def purpose(name: str):
    """Model calls in this block are counted under `name`, not as the conversation: the
    reviewer, the choice of memories and so on are extra, and the user should see how many tokens they take."""
    before = getattr(_purpose, "name", "chat")
    _purpose.name = name
    try:
        yield
    finally:
        _purpose.name = before


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict
    # as the model wrote them, and so they go back into the history. Written anew, Chinese became \uXXXX, six
    # characters for one: DeepSeek reads the JSON and does not mind, but a service that takes the text as it is
    # would bill all of them, and not find its own reply in its cache. Our own estimate counted them, too
    raw: str = field(default="", repr=False, compare=False)
    problem: str = field(default="", repr=False, compare=False)  # they were not a JSON object: why


@dataclass
class LLMResponse:
    content: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cached_tokens: int | None = None  # of the prompt tokens. None: the service does not say
    spent: dict | None = None  # what this step has taken, see Agent._ask(). It stays with the message
    first_at: float | None = None  # time.monotonic(), when the first of it came
    reasoning_content: str | None = None
    # more of its thinking that the service wants back as it was, see LLM._with_thoughts():
    # {"of": which service and model, and "blocks", "details" or "signatures"}
    thoughts: dict | None = None
    cut_off: bool = False  # it has reached max_tokens, so its end is missing
    looped: bool = False  # stopped early: it said the same again and again, see looping()
    # what the service searched for by itself, see LLM.server_search: {"id", "queries", "sources"}
    searches: list[dict] = field(default_factory=list)

    @property
    def message(self) -> dict:
        """Convert to OpenAI message format for appending to history."""
        msg: dict = {"role": "assistant", "content": self.content or None}
        if self.tool_calls:
            msg["tool_calls"] = [
                {
                    "id": tc.id,
                    "type": "function",
                    "function": {
                        "name": tc.name,
                        "arguments": tc.raw or json.dumps(tc.arguments, ensure_ascii=False),
                    },
                }
                for tc in self.tool_calls
            ]
        # also without a call: with tools in the request DeepSeek wants the thinking of every turn back
        if self.reasoning_content is not None:
            msg["reasoning_content"] = self.reasoning_content
        if self.thoughts:
            msg["thoughts"] = self.thoughts
        if self.searches:
            msg["searches"] = self.searches
        if self.spent:
            msg["spent"] = self.spent
        return msg


class LateThinking(str):
    """A piece of thinking that came when the reply had begun already: some services send its end after the first
    letters. It belongs to the thinking before, and must not cut the reply in two."""


_ABOUT = re.compile(r'"(?:file_path|path|url|query)"\s*:\s*("(?:[^"\\]|\\.)*")')


class CallReport:
    """Tells of a call while the model still writes it: a long file takes a minute, and nothing was to be seen of it."""

    EVERY = 0.25  # seconds

    def __init__(self, tell, names: dict[str, str]):
        self._tell, self._names, self._next = tell, names, 0.0

    def grown(self, call: dict) -> None:
        if self._tell is None or not call["name"] or (now := time.monotonic()) < self._next:
            return
        self._next = now + self.EVERY
        found = _ABOUT.search(call["args"][:4000])
        try:
            about = restore(json.loads(found[1]), self._names) if found else ""
        except ValueError:
            about = ""
        self._tell(call["name"], about[:300], len(call["args"]))


def _counted(callback, shown: dict, kind: str):
    def show(text: str) -> None:
        shown[kind] += len(text)
        callback(text)
    return callback and show


LOOP_CHECK_EVERY, LOOP_MIN, LOOP_WINDOW, LOOP_SPAN, LOOP_TIMES = 2000, 8000, 200, 16000, 4


def looping(text: str) -> bool:
    """Does it end in the same passage again and again? The last LOOP_WINDOW characters
    LOOP_TIMES times within the last LOOP_SPAN. Thinking that goes round in circles does
    not end by itself: it runs to the output limit, and a larger limit only costs more."""
    if len(text) < LOOP_MIN:
        return False
    tail = text[-LOOP_WINDOW:]
    return len(set(tail)) > 10 and text[-LOOP_SPAN:].count(tail) >= LOOP_TIMES


def estimate_request(params: dict) -> tuple[int, int]:
    """(input tokens, most output tokens) of one request, before sending.

    The input is the compactor's estimate plus the tool schemas, which are
    sent along on every call. The output is the configured cap: the real
    length is unknown. Without a cap only the input is counted.
    """
    input_tokens = estimate_tokens(params.get("messages") or [])
    if params.get("tools"):
        input_tokens += _approx_tokens(json.dumps(params["tools"], ensure_ascii=False))
    cap = params.get("max_tokens") or params.get("max_completion_tokens") or 0
    return input_tokens, cap


def _cached_tokens(usage) -> int | None:
    """How much of the input came from the service's cache. None: it does not say."""
    found = getattr(usage, "prompt_cache_hit_tokens", None)  # DeepSeek, and anthropic_api.py
    if found is None:
        found = getattr(getattr(usage, "prompt_tokens_details", None), "cached_tokens", None)
    return found if isinstance(found, int) else None


def _adapt_rejected_param(params: dict, exc: BadRequestError) -> bool:
    """Translate or drop one parameter a provider rejected with a 400.

    Newer OpenAI models (gpt-5, o-series) accept only ``max_completion_tokens``
    and the default temperature; the 400 message quotes the offender
    (``'max_tokens'``). Keep that name quoted: the rejection text
    for ``max_completion_tokens`` must not re-trigger the translation.
    Returns False when nothing recognizable was rejected.
    """
    message = str(exc).lower()
    if "'max_tokens'" in message and "max_tokens" in params:
        params["max_completion_tokens"] = params.pop("max_tokens")
        return True
    if "temperature" in message and "temperature" in params:
        params.pop("temperature")
        return True
    return False


def _join(details: list[dict], part: dict) -> None:
    """The next piece of OpenRouter's `reasoning_details`. A block comes in many, with the same index."""
    last = details[-1] if details else {}
    if last.get("type") != part.get("type") or last.get("index") != part.get("index") or part.get("index") is None:
        details.append(dict(part))
        return
    for name, value in part.items():
        if name in ("text", "summary", "data") and isinstance(value, str):
            last[name] = (last.get(name) or "") + value
        elif value is not None:
            last[name] = value


def _suspects(messages: list[dict], new: set[str]) -> list[set[str]]:
    """Which pictures to leave out of a rejected request: first the new ones
    of the latest message that has any, then all new ones."""
    for message in reversed(messages):
        latest = {a["path"] for a in images(message)} & new
        if latest:
            return [latest, new] if latest != new else [new]
    return []


MAX_SOURCES = 8  # of one search, kept in the history


def _plain(value) -> dict:
    """Fields that only some services send come as dicts, or from litellm as objects."""
    if hasattr(value, "model_dump"):
        value = value.model_dump()
    return value if isinstance(value, dict) else {}


def deepseek_search(call) -> dict | None:
    """One finished search of deepseek_web_search, from its server_tool_calls."""
    call = _plain(call)
    if not call.get("id") or call.get("status") not in (None, "completed"):
        return None
    action = call.get("action") if isinstance(call.get("action"), dict) else {}
    queries = [q for q in action.get("queries") or [action.get("query")] if isinstance(q, str) and q.strip()]
    found = [s for s in call.get("sources") or () if isinstance(s, dict) and isinstance(s.get("url"), str)]
    if isinstance(action.get("url"), str):  # a page it opened
        found.insert(0, {"url": action["url"], "title": action.get("title") or action["url"]})
    if not queries and not found:
        return None
    return {"id": str(call["id"]), "queries": queries,
            "sources": [{"title": str(s.get("title") or s["url"]), "url": s["url"]} for s in found][:MAX_SOURCES]}


def search_note(searches: list[dict]) -> str:
    """For the model: what it searched for in a reply, and the pages it found."""
    queries = [q for s in searches for q in s.get("queries") or ()]
    sources = list({s["url"]: s for search in searches for s in search.get("sources") or ()}.values())[:MAX_SOURCES]
    said = "; ".join(f"{s['title']} <{s['url']}>" for s in sources)
    asked = ", ".join(json.dumps(q, ensure_ascii=False) for q in queries)
    return f"[Searched the web while writing this ({asked or 'pages'}). Sources: {said or 'none'}]"


class LLM:
    # on_images_hidden(model, reason): the model gets a text instead of pictures,
    # because it is "blind" or, with the service's own words, because of a picture
    on_images_hidden = None
    # whether a model sees pictures, for which models we said that it does not,
    # and the paths of the pictures that the service has accepted before.
    # Replaced, never changed in place, so these defaults stay empty
    _sees: dict[str, bool] = {}  # noqa: RUF012
    _told: frozenset[str] = frozenset()
    _accepted: frozenset[str] = frozenset()
    # how much context the user wants to use at most, what the settings of the service say
    # that it takes, and what limits.py knows about each model
    window: int | None = None
    model_window: int | None = None
    _limits: dict[str, dict] = {}  # noqa: RUF012
    # a reply that was cut off is tried again with this max_tokens. None: not at all
    larger_output: int | None = None
    effort = ""  # how long it should think, see effort.py. "": nothing was chosen
    _no_thoughts: frozenset[str] = frozenset()  # services that have refused them, see _with_thoughts()
    protocol = "openai"
    total_cached_tokens: int | None = None  # None: no service has reported it, so we do not know
    # a search that the service runs itself, declared with the tools of the conversation, see
    # searchsource.py. on_server_search(search): it has searched. on_server_search_lost(reason): it refused the tool
    server_search: dict | None = None
    on_server_search = None
    on_call = None  # (name, what it is about, characters so far): a call that is being written, see CallReport
    on_server_search_lost = None
    # on_retry(attempt, max_attempts, reason): transient network/server retry during chat. With a fourth
    # argument, {"text", "thinking"}: so many characters were shown already, and come again from the beginning
    on_retry = None

    def __init__(
        self,
        model: str,
        api_key: str,
        base_url: str | None = None,
        fallback_models: list[str] | tuple[str, ...] | None = None,
        on_fallback=None,
        protocol: str = "openai",
        auth: str = "bearer",
        **kwargs,
    ):
        self.model = model
        self.connect(api_key, base_url, protocol, auth)
        self.fallback_models = tuple(dict.fromkeys(m.strip() for m in fallback_models or () if m.strip()))
        self.on_fallback = on_fallback
        self.extra = kwargs  # temperature, max_tokens, etc.
        self.total_prompt_tokens = 0
        self.total_completion_tokens = 0
        self.usage_by_purpose: dict[str, dict[str, int]] = {}
        self._usage_lock = threading.Lock()
        self._cancel_event = threading.Event()
        self._active_streams: dict[int, object] = {}
        self._abort_lock = threading.Lock()
        self._owned_client = None

    def _cancel_state(self):
        event = self.__dict__.get("_cancel_event")
        if event is None:
            event = self.__dict__["_cancel_event"] = threading.Event()
        streams = self.__dict__.get("_active_streams")
        if streams is None:
            streams = self.__dict__["_active_streams"] = {}
        lock = self.__dict__.get("_abort_lock")
        if lock is None:
            lock = self.__dict__["_abort_lock"] = threading.Lock()
        return event, streams, lock

    def _cancelled(self) -> bool:
        event = self.__dict__.get("_cancel_event")
        return bool(event is not None and event.is_set() and getattr(_purpose, "name", "chat") != "side question")

    def _check_cancelled(self) -> None:
        if self._cancelled():
            raise KeyboardInterrupt

    def _sleep(self, seconds: float) -> None:
        if time.sleep is not _REAL_SLEEP or getattr(_purpose, "name", "chat") == "side question":
            time.sleep(seconds)
            self._check_cancelled()
            return
        event, _, _ = self._cancel_state()
        if event.wait(seconds):
            raise KeyboardInterrupt

    def abort(self) -> None:
        """Immediately cancel in-flight requests and close active sockets so Windows does not stall."""
        event, streams, lock = self._cancel_state()
        event.set()
        with lock:
            active = list(streams.values())
            streams.clear()
            current, owned = self.__dict__.get("client"), self._take_owned()
        for stream in active:
            with contextlib.suppress(Exception):
                stream.close()
        if owned is not None:
            _abort_client(owned)
        else:
            _close_http_sockets(_http_of(current))

    def _take_owned(self):
        """The cached client, which is then forgotten, or None if it is not one that we have made."""
        client = self.__dict__.get("client")
        if client is None or client is not self.__dict__.get("_owned_client"):
            return None
        del self.__dict__["client"]
        self.__dict__["_owned_client"] = None
        return client

    def reset_cancel(self) -> None:
        event = self.__dict__.get("_cancel_event")
        if event is not None:
            event.clear()

    def _reset_client(self) -> None:
        """Drop a cached owned HTTP client so the next retry opens a fresh TCP/TLS connection."""
        _, _, lock = self._cancel_state()
        with lock:
            owned = self._take_owned()
        if owned is not None:
            _abort_client(owned)

    def _before_retry(self, attempt: int, most: int, exc: Exception, shown: dict | None = None) -> None:
        if isinstance(exc, APIConnectionError):  # a timeout is one as well
            self._reset_client()
        self._notify_retry(attempt + 1, most, exc, shown)
        self._sleep(2 ** attempt)

    def _notify_retry(self, attempt: int, max_attempts: int, exc: Exception, shown: dict | None = None) -> None:
        callback = getattr(self, "on_retry", None)
        if callback is None or getattr(_purpose, "name", "chat") != "chat":
            return
        if isinstance(exc, APITimeoutError):
            reason = "timeout"
        elif isinstance(exc, APIConnectionError):
            reason = "connection"
        elif isinstance(exc, RateLimitError):
            reason = "rate_limit"
        else:
            code = getattr(exc, "status_code", None)
            reason = f"http_{code}" if code else "server"
        with contextlib.suppress(Exception):
            callback(attempt, max_attempts, reason, *([shown] if shown and any(shown.values()) else []))

    def connect(self, api_key: str, base_url: str | None = None, protocol: str = "openai", auth: str = "bearer",
                context: int | None = None) -> None:
        """Use another service from the next request on. What was spent still counts.
        context: how much its models take, if the user has said so."""
        self.model_window = context or None
        self.protocol = protocol
        self._connection = api_key, base_url, auth
        if (old := self._take_owned()) is not None:
            _abort_client(old)
        self.__dict__.pop("client", None)
        # the same name may mean another model
        self._sees, self._told, self._accepted, self._limits = {}, frozenset(), frozenset(), {}

    @cached_property
    def client(self):
        api_key, base_url, auth = self._connection
        options = {"timeout": _llm_timeout(), "limits": _http_limits()}
        if self.protocol == "anthropic":
            from .anthropic_api import AnthropicClient
            made = AnthropicClient(api_key, base_url or "https://api.anthropic.com/v1", auth, **options)
        else:
            from .openai_api import OPENAI, Client
            made = Client(api_key, base_url or OPENAI, auth, **options)
        self.__dict__["_owned_client"] = made
        return made

    @staticmethod
    def _is_transient_error(exc: Exception) -> bool:
        if isinstance(exc, (RateLimitError, APITimeoutError, APIConnectionError)):
            return True
        return isinstance(exc, APIError) and (getattr(exc, "status_code", None) or 0) >= 500

    def _create_stream(self, params: dict):
        """Create one stream, adapting only parameters the provider names in a 400."""
        while True:
            try:
                return self._call_with_retry(params)
            except BadRequestError as e:
                if (self._learn_limit(params, e) or self._learn_effort(params, e) or self._drop_server_search(params, e)
                        or _adapt_rejected_param(params, e)):
                    continue
                if "stream_options" not in params:
                    raise
                params.pop("stream_options")

    def _drop_server_search(self, params: dict, exc: BadRequestError) -> bool:
        """The service does not run the search tool after all: for this model, say, or since it
        was tried. The conversation goes on without it, and web_fetch is still there."""
        tool = self.server_search
        if tool is None or not any(t is tool for t in params.get("tools") or ()):
            return False
        text = str(exc).lower()
        if not any(word in text for word in ("tool", "web_search", str(tool.get("type")))):
            return False
        params["tools"] = [t for t in params["tools"] if t is not tool]
        self.server_search = None
        if self.on_server_search_lost is not None:
            self.on_server_search_lost(" ".join(str(exc).split())[:300])
        return True

    # -- sizes ---------------------------------------------------------------------

    def _key(self, model: str) -> str:
        """Under what name something about a model is remembered: another service may have another one."""
        endpoint = getattr(self, "base_url", None) or getattr(self.__dict__.get("client"), "base_url", None)
        if not endpoint and hasattr(self, "_connection"):
            endpoint = self._connection[1] or ("https://api.anthropic.com/v1" if self.protocol == "anthropic" else "https://api.openai.com/v1")
        return limits.key_of(str(endpoint or ""), model)

    def _known(self, model: str) -> dict:
        if model not in self._limits:
            self._limits = {**self._limits, model: limits.recall(self._key(model))}
        return self._limits[model]

    def context_window(self, model: str | None = None) -> int | None:
        """The smaller one of what the user wants to use and what the model takes."""
        sizes = [n for n in (self.window, self.model_window, self._known(model or self.model).get("context")) if n]
        return min(sizes) if sizes else None

    def cache_lasts(self) -> int:
        """Seconds after which the service has forgotten what it was sent. OpenAI and Anthropic keep it for minutes, or
        an hour at most, and so did the relays we have looked at. DeepSeek itself says: a few hours to a few days."""
        return 86_400 if self._key(self.model).startswith("api.deepseek.com ") else 3_600

    def output_cap(self, wanted: int, model: str | None = None, prompt: int | None = None) -> int:
        """Compaction begins when 80% of the context are full, see context.py, so the
        other 20% are what a reply can always have. A shorter request (prompt: its
        estimated input) may use what is left of the window: an independent check
        of a few thousand tokens must not be cut off in a small window."""
        model = model or self.model
        window = self.context_window(model)
        room = window and max(window // 5, window - int((prompt or window) * 1.2) - 256)
        return min(n for n in (wanted, self._known(model).get("output"), room) if n)

    def _learn_limit(self, params: dict, exc: BadRequestError) -> bool:
        """Was the request refused because of a size? True: it asked for too long a reply,
        and has been corrected. Raises ContextTooLong if it is too long itself."""
        model, message = params["model"], str(exc)
        name = "max_completion_tokens" if "max_completion_tokens" in params else "max_tokens"
        asked = params.get(name) or 0
        if context := limits.context_in(message, model):
            self._remember(model, context=context)
            cap = min(asked, context // 5)
            if cap < asked and estimate_request({**params, name: cap})[0] + cap <= context:
                params[name] = cap
                return True
            raise ContextTooLong(context, message) from exc
        if output := limits.output_in(message, asked, model):
            self._remember(model, output=output)
            params[name] = output
            return True
        return False

    def _remember(self, model: str, **found) -> None:
        limits.remember(self._key(model), **found)
        self._limits = {**self._limits, model: {**self._known(model), **found}}

    # -- thinking ------------------------------------------------------------------

    def efforts(self, model: str | None = None) -> tuple[str, ...] | None:
        """The levels that this model has. None: nobody knows."""
        model = model or self.model
        return effort.supported(model, self._known(model).get("efforts"))

    def _level(self, model: str, most: str = "") -> str:
        """What this model is asked for."""
        levels = self.efforts(model)
        if not self.effort and levels is None:
            return ""  # it may not know the field at all, and nobody has asked for it
        return effort.nearest(most or self.effort or effort.USUAL, levels)

    def _thinking(self, model: str) -> dict:
        """The same as fields of the request."""
        around = self.effort == "xhigh" and getattr(_purpose, "name", "chat") not in FULL_EFFORT
        return effort.parameters(self._level(model, "high" if around else ""), model, self.protocol, self._key(model).split(" ")[0], self._known(model).get("off"))

    def effort_state(self) -> dict:
        """chosen: by the user. used: what this model calls it, "" if it is not asked for. levels: those of the model, null if unknown.
        ignored: it was told not to think, and does."""
        levels, used = self.efforts(), self._level(self.model)
        ignored = used == "none" and self._known(self.model).get("off") == "ignored"
        return {"chosen": self.effort or effort.USUAL, "used": used, "levels": None if levels is None else list(levels), **({"ignored": True} if ignored else {})}

    def _learn_effort(self, params: dict, exc: BadRequestError) -> bool:
        """Was it refused because of the thinking? True: corrected, and remembered for the next time."""
        message, model = str(exc), params["model"]
        if "reasoning_content" in message:  # of turns from before we kept it, or of another model
            lacking = [m for m in params["messages"] if m["role"] == "assistant" and "reasoning_content" not in m]
            params["messages"] = [{**m, "reasoning_content": ""} if any(m is n for n in lacking) else m for m in params["messages"]]
            return bool(lacking)
        if re.search(r"signature|thinking\W{0,3} block|reasoning_details|extra_content", message) and any(
                {"thinking_blocks", "reasoning_details"} & m.keys() or any("extra_content" in c for c in m.get("tool_calls") or ()) for m in params["messages"]):
            self._no_thoughts |= {self._source(model)}
            params["messages"] = [{**{k: v for k, v in m.items() if k not in ("thinking_blocks", "reasoning_details")}, **({"tool_calls": [
                {k: v for k, v in c.items() if k != "extra_content"} for c in m["tool_calls"]]} if m.get("tool_calls") else {})} for m in params["messages"]]
            return True
        sent = [name for name in effort.NAMES if name in params]
        thinking = params.get("output_config") or (params.get("extra_body") or {}).get("reasoning") or {}
        level = effort.nearest(self.effort, self.efforts(model)) if self.effort == "off" else ""
        asked = params.get("reasoning_effort") or thinking.get("effort", "") or level
        # some name only the value, in quotes
        if not sent or not re.search(rf"effort|thinking|reasoning|['\"`]{asked}['\"`]", message, re.IGNORECASE):
            return False
        if asked == "none" and self._known(model).get("off") == "reasoning":  # it only does not know this other way to say it
            self._remember(model, off="ignored")
            for name in sent:
                del params[name]
            params.update(self._thinking(model))
            return True
        levels = effort.named_in(message, asked)
        if asked == "none" and not levels:  # it always thinks. How long, it can still be told
            levels = [known for known in self.efforts(model) or () if known != asked]
        self._remember(model, efforts=levels)
        for name in sent:
            del params[name]
        params.update(self._thinking(model))
        return True

    def _source(self, model: str) -> str:
        return f"{self.protocol} {self._key(model)}"

    def _with_thoughts(self, messages: list[dict], model: str) -> list[dict]:
        """Some services want more back than the text of the thinking, above all between the calls of
        one turn: Anthropic its signed blocks, OpenRouter `reasoning_details`, and Gemini a signature
        with each call. Only who has written them can read them, so nobody else gets them.

        What the service searched for by itself is gone after the request, at DeepSeek: "only
        the answer text" goes on. So the model would later deny that it has searched at all.
        A line at the end of its reply keeps what it searched for and where it looked."""
        if not any("thoughts" in m or "searches" in m for m in messages):
            return messages
        source, out = self._source(model), []
        for message in messages:
            if searches := message.get("searches"):
                message = {k: v for k, v in message.items() if k != "searches"}
                message["content"] = f"{message.get('content') or ''}\n\n{search_note(searches)}".strip()
            if thoughts := message.get("thoughts"):
                message = {k: v for k, v in message.items() if k != "thoughts"}
                if thoughts["of"] == source and source not in self._no_thoughts:
                    if "blocks" in thoughts:
                        message["thinking_blocks"] = thoughts["blocks"]
                    if "details" in thoughts:
                        message["reasoning_details"] = thoughts["details"]
                    if signatures := thoughts.get("signatures"):
                        message["tool_calls"] = [{**c, "extra_content": signatures[c["id"]]} if c["id"] in signatures else c for c in message["tool_calls"]]
            out.append(message)
        return out

    # -- pictures ------------------------------------------------------------------

    def can_see(self, model: str | None = None) -> bool:
        """Does this model see pictures? Asks it the first time (vision.py)."""
        model = model or self.model
        if model in self._sees:
            return self._sees[model]
        key = self._key(model)
        sees = vision.recall(key)
        if sees is None:
            sees = self._read_number(model)
            if sees is None:
                sees = bool(self._read_number(model))
            vision.remember(key, sees)
        self._sees = {**self._sees, model: sees}
        return sees

    def _pictures_apart(self, model: str) -> bool:
        """Do pictures of tool results have to follow in a message of the user? Anthropic has a place for them."""
        if self.protocol == "anthropic":
            return False
        key = self._key(model)
        if (there := vision.recall(key, tool=True)) is None:
            there = self._read_number(model, tool=True)
            if there is None:
                there = bool(self._read_number(model, tool=True))
            vision.remember(key, there, tool=True)
        return not there

    def _pictures_at_once(self, model: str) -> int:
        """How many pictures of one request does the model get to see? Asked once, when it matters, see vision.py."""
        key = self._key(model)
        if (shown := vision.at_once(key)) is None:
            messages, numbers = vision.many()
            try:
                with purpose("vision test"):
                    reply = self._drain(self._create_stream({"model": model, "messages": messages, "stream": True, **self.extra,
                                                             "stream_options": {"include_usage": True}}), None, None, model=model)
                shown = vision.seen_of(numbers, reply.content)
            except BadRequestError:
                shown = None  # it says itself that these are too many
            shown = max(1, shown) if shown else vision.MANY
            vision.remember_at_once(key, shown)
        return shown

    def _read_number(self, model: str, tool: bool = False) -> bool | None:
        """None: it names another number, so it has misread or made one up."""
        messages, number = vision.question(tool)
        params = {"model": model, "messages": messages, "stream": True, **self.extra, "stream_options": {"include_usage": True}, **({"tools": [vision.TOOL]} if tool else {})}
        try:
            with purpose("vision test"):
                reply = self._drain(self._create_stream(params), None, None, model=model)
        except BadRequestError:
            return False  # the honest kind: an error for any picture
        return True if number in reply.content else False if "none" in reply.content.lower() else None

    def _open_stream(self, params: dict, messages: list[dict]):
        """_create_stream() for messages that may have pictures.

        A picture the service rejects (damaged, too many pixels) would make it
        reject every later request too, since the history is sent again each
        time. So the new ones are taken out, for good, and the request is repeated."""
        model = params["model"]
        blind = any(map(images, messages)) and not self.can_see(model)
        apart = not blind and any(m["role"] == "tool" and images(m) for m in messages) and self._pictures_apart(model)
        most = self._pictures_at_once(model) if not blind and sum(len(images(m)) for m in messages) > vision.MANY else vision.MANY
        params["messages"], sent = to_api(messages, blind, apart=apart, most=most)
        if blind and model not in self._told:
            self._told |= {model}
            self._tell_hidden(model, "blind")
        try:
            stream = self._create_stream(params)
        except BadRequestError as e:
            why = " ".join(str(e).split())[:300]
            for suspects in _suspects(messages, sent - self._accepted):
                params["messages"], sent = to_api(messages, blind, dict.fromkeys(suspects, why), apart, most)
                params["stream_options"] = {"include_usage": True}  # _create_stream may have given it up
                with contextlib.suppress(BadRequestError):
                    stream = self._create_stream(params)
                    break
            else:
                raise  # it was not the pictures
            for a in (a for m in messages for a in images(m) if a["path"] in suspects):
                a["refused"] = why  # in the history itself, so that it is saved with the session
            self._tell_hidden(model, why)
        self._accepted |= sent
        return stream

    def _tell_hidden(self, model: str, reason: str) -> None:
        if self.on_images_hidden is not None:
            self.on_images_hidden(model, reason)

    # -- chat ----------------------------------------------------------------------

    def chat(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
        on_token=None,
        on_reasoning=None,
        max_tokens: int | None = None,
    ) -> LLMResponse:
        """Stream one response.
        max_tokens: how long this one may be, instead of the usual limit."""
        budget = getattr(self, "task_budget", None)
        if budget:
            budget.check()
            remaining = budget.settings["max_tokens"] - budget.data["tokens"]
            estimated, _ = estimate_request({"messages": messages, "tools": tools})
            if estimated >= remaining:
                from .runs import RunLimit
                raise RunLimit("Estimated request exceeds remaining task token budget")
            max_tokens = min(max_tokens or self.extra.get("max_tokens") or remaining, remaining - estimated)
        response = self._chat(messages, tools, on_token, on_reasoning, max_tokens)
        if budget and not response.prompt_tokens and not response.completion_tokens:
            # A missing usage report must not silently buy unlimited requests.
            budget.unmetered = True
            budget.check()
        return response

    def _chat(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
        on_token=None,
        on_reasoning=None,
        max_tokens: int | None = None,
    ) -> LLMResponse:
        """Send messages, stream back response, handle tool calls.

        on_reasoning, when given, receives reasoning deltas from thinking
        models. What has to go along with the following requests is kept:
        reasoning_content for DeepSeek and Kimi, for others see _with_thoughts().
        """
        messages, names = shorten(messages)
        models = (self.model, *(m for m in self.fallback_models if m != self.model))
        for model_index, model in enumerate(models):
            params: dict = {
                "model": model,
                "messages": messages,  # _open_stream() puts the pictures in
                "stream": True,
                **self.extra,
                "stream_options": {"include_usage": True},
            }
            if tools:
                params["tools"] = tools
                if self.server_search is not None and getattr(_purpose, "name", "chat") == "chat":
                    params["tools"] = [*tools, self.server_search]
            params.update(self._thinking(model))
            if wanted := max_tokens or params.get("max_tokens"):
                window = self.context_window(model)  # a reply that always fits needs no look at the whole conversation
                prompt = estimate_request(params)[0] if window and wanted > window // 5 else None
                params["max_tokens"] = self.output_cap(wanted, model, prompt)

            self._check_cancelled()
            try:
                stream = self._open_stream(params, self._with_thoughts(messages, model))
            except Exception as e:
                self._check_cancelled()
                # Fallback is only for a request that never started streaming.
                # A 400 or an exhausted mid-stream retry must not be hidden by
                # replaying already visible output through another model.
                if model_index + 1 < len(models) and self._is_transient_error(e):
                    continue
                raise

            quiet, off = self._level(model) == "none", self._known(model).get("off")
            cachelog.sent(params)
            if model_index and getattr(self, "on_fallback", None):
                self.on_fallback(model)
            for attempt in range(3):
                self._check_cancelled()
                shown = {"text": 0, "thinking": 0}
                try:
                    reply = self._drain(stream, _counted(on_token, shown, "text"), _counted(on_reasoning, shown, "thinking"), model=model, names=names, asked=lambda params=params: estimate_request(params)[0])
                    if quiet and (reply.reasoning_content or "").strip() and self._known(model).get("off") == off != "ignored":
                        self._remember(model, off=effort.after_thinking(off, self.protocol, self._key(model).split(" ")[0]))
                    return reply
                except Exception as e:
                    self._check_cancelled()
                    if attempt == 2 or not LLM._is_transient_error(e):
                        raise
                    # Nothing has been executed yet, so re-issuing this same model's
                    # request is safe. Create-time retries stay in _call_with_retry.
                    self._before_retry(attempt, 2, e, shown)
                stream = self._create_stream(params)

    def _drain(self, stream, on_token, on_reasoning, model: str | None = None, asked=lambda: 0, names: dict | None = None) -> LLMResponse:
        """Consume one stream into an LLMResponse. names: see addresses.py. asked(): the estimated input, for a stream stopped early."""
        content_parts: list[str] = []
        reasoning_parts: list[str] | None = None
        blocks, details, signatures, said = [], [], {}, 0
        tc_map: dict[int, dict] = {}  # index -> {id, name, arguments_str}
        prompt_tok = 0
        completion_tok = 0
        cached = finish = served = first = None
        looped, checked, thought = False, 0, 0
        searches: dict[str, dict] = {}
        spoken, silent = Restoring(names or {}), Restoring(names or {})
        report = CallReport(self.on_call, names or {})

        def think(piece: str, kept: bool) -> None:
            if piece and kept:
                reasoning_parts.append(piece)
            if piece and on_reasoning:
                # one that thinks between two parts of its reply says so with blocks, and there it stays where it is
                on_reasoning(LateThinking(piece) if said and kept and not blocks and not details else piece)

        def say(piece: str) -> None:
            if piece:
                content_parts.append(piece)
                if on_token:
                    on_token(piece)

        _, streams, lock = self._cancel_state()
        stream_key = id(stream)
        with lock:
            if self._cancelled():
                with contextlib.suppress(Exception):
                    stream.close()
                raise KeyboardInterrupt
            streams[stream_key] = stream
        try:
            for chunk in stream:
                self._check_cancelled()
                # usage info comes in the final chunk; getattr-style reads stay safe
                # across OpenAI SDK objects and litellm's provider-varying shapes
                usage = getattr(chunk, "usage", None)
                if usage:
                    # some providers send usage with null fields; coerce to 0 so the
                    # running totals below don't blow up on int + None
                    prompt_tok = getattr(usage, "prompt_tokens", 0) or 0
                    completion_tok = getattr(usage, "completion_tokens", 0) or 0
                    cached = _cached_tokens(usage)
                    served = [getattr(chunk, "model", None), getattr(chunk, "system_fingerprint", None)]

                if not getattr(chunk, "choices", None):
                    continue
                delta = chunk.choices[0].delta
                if first is None and any(getattr(delta, part, None) for part in ("content", "reasoning_content", "reasoning", "tool_calls", "thinking_block")):
                    first = time.monotonic()
                finish = getattr(chunk.choices[0], "finish_reason", None) or finish

                # thinking models stream their chain-of-thought separately; show
                # it when someone is listening, but never mix it into the reply.
                # reasoning_content is the DeepSeek/Kimi dialect, reasoning is
                # what aggregators like OpenRouter normalize it to
                reasoning_content = getattr(delta, "reasoning_content", None)
                if reasoning_content is not None:
                    if reasoning_parts is None:
                        reasoning_parts = []
                    thought += len(reasoning_content)
                if reasoning := reasoning_content or getattr(delta, "reasoning", None):
                    think(silent.add(reasoning), bool(reasoning_content))

                # searches that the service has made: DeepSeek's server_tool_calls, or what anthropic_api.py found
                found_searches = [deepseek_search(call) for step in getattr(delta, "server_tool_calls", None) or ()
                                  for call in _plain(step).get("calls") or ()]
                if search := getattr(delta, "server_search", None):
                    found_searches.append(search)
                for search in found_searches:
                    if search and search["id"] not in searches:
                        searches[search["id"]] = search
                        if self.on_server_search is not None:
                            self.on_server_search(search)

                if block := getattr(delta, "thinking_block", None):  # see anthropic_api.py
                    blocks.append({"at": said, "block": block})
                found = getattr(delta, "reasoning_details", None)
                for part in found if isinstance(found, list) else ():
                    _join(details, part)

                # accumulate text
                if getattr(delta, "content", None):
                    think(silent.rest(), reasoning_parts is not None)
                    said += len(delta.content)
                    say(spoken.add(delta.content))

                # a reply that repeats itself would go on until max_tokens, minutes and many tokens later
                grown = said + thought
                if grown >= checked + LOOP_CHECK_EVERY:
                    checked = grown
                    if looping("".join(reasoning_parts or ())) or looping("".join(content_parts)):
                        looped, finish = True, "length"
                        break

                # accumulate tool calls across chunks
                if getattr(delta, "tool_calls", None):
                    for tc_delta in delta.tool_calls:
                        idx = tc_delta.index
                        if idx not in tc_map:
                            tc_map[idx] = {"id": "", "name": "", "args": ""}
                        if tc_delta.id:
                            tc_map[idx]["id"] = tc_delta.id
                        if isinstance(extra := getattr(tc_delta, "extra_content", None), dict):
                            signatures[idx] = extra
                        if tc_delta.function:
                            if tc_delta.function.name:
                                tc_map[idx]["name"] = tc_delta.function.name
                            if tc_delta.function.arguments:
                                tc_map[idx]["args"] += tc_delta.function.arguments
                            report.grown(tc_map[idx])
            think(silent.rest(), reasoning_parts is not None)
            say(spoken.rest())
        except BaseException:
            with contextlib.suppress(Exception):
                stream.close()
            if self._cancelled():
                raise KeyboardInterrupt from None
            raise
        finally:
            with lock:
                streams.pop(stream_key, None)

        # parse accumulated tool calls
        parsed: list[ToolCall] = []
        for idx in sorted(tc_map):
            raw = tc_map[idx]
            text, problem = restore(raw["args"].strip(), names or {}) or "{}", ""
            try:
                args = json.loads(text)
                if not isinstance(args, dict):
                    raise ValueError("not an object")  # noqa: TRY004 -- one kind of problem for the model
            except ValueError as e:
                args, text, problem = {}, "{}", str(e)
            parsed.append(ToolCall(id=raw["id"], name=raw["name"], arguments=args, raw=text, problem=problem))

        if looped:
            with contextlib.suppress(Exception):
                stream.close()  # the service stops generating, and no usage comes: count it ourselves
            from .context import _approx_tokens
            prompt_tok = prompt_tok or asked()
            completion_tok = completion_tok or _approx_tokens("".join(reasoning_parts or ()) + "".join(content_parts)) or 1
        self._count(model or self.model, prompt_tok, completion_tok, cached)
        cachelog.answered(getattr(_purpose, "name", "chat"), prompt_tok, cached, served)
        kept = {"blocks": blocks, "details": details, "signatures": {tc_map[i]["id"]: extra for i, extra in signatures.items()}}
        kept = {name: value for name, value in kept.items() if value}

        return LLMResponse(
            content="".join(content_parts),
            tool_calls=parsed,
            prompt_tokens=prompt_tok,
            completion_tokens=completion_tok,
            cached_tokens=cached,
            reasoning_content=(
                "".join(reasoning_parts) if reasoning_parts is not None else None
            ),
            thoughts={"of": self._source(model or self.model), **kept} if kept else None,
            cut_off=finish == "length",
            looped=looped,
            first_at=first,
            searches=list(searches.values()),
        )

    def _count(self, model: str, prompt: int, completion: int, cached: int | None) -> None:
        with self._usage_lock:
            self.total_prompt_tokens += prompt
            self.total_completion_tokens += completion
            if cached is not None:
                self.total_cached_tokens = (self.total_cached_tokens or 0) + cached
            if hasattr(self, "usage_by_purpose"):
                usage = self.usage_by_purpose.setdefault(getattr(_purpose, "name", "chat"), {"calls": 0, "prompt": 0, "completion": 0})
                for name, n in (("calls", 1), ("prompt", prompt), ("completion", completion)):
                    usage[name] += n
                if cached is not None:  # `cacheable`: the input of those calls that came with this number
                    usage["cached"] = usage.get("cached", 0) + cached
                    usage["cacheable"] = usage.get("cacheable", 0) + prompt

    def _call_with_retry(self, params: dict, max_retries: int = 3):
        """Retry on transient errors with exponential backoff."""
        for attempt in range(max_retries):
            self._check_cancelled()
            try:
                return self.client.chat.completions.create(**params)
            except Exception as e:
                self._check_cancelled()
                if attempt == max_retries - 1 or not self._is_transient_error(e):
                    raise
                self._before_retry(attempt, max_retries - 1, e)


class LiteLLM(LLM):
    """LLM backend via LiteLLM, supporting 100+ providers.

    Use this when your target provider is NOT OpenAI-compatible
    (AWS Bedrock, Google Vertex, Cohere, etc.) or when you want
    a single interface to switch between any provider by changing
    the model string.

    Set MINICODER_PROVIDER=litellm and use LiteLLM model strings
    like ``anthropic/claude-3-haiku``, ``bedrock/anthropic.claude-v2``,
    ``vertex_ai/gemini-pro``, etc.
    """

    def __init__(
        self,
        model: str,
        api_key: str | None = None,
        base_url: str | None = None,
        fallback_models: list[str] | tuple[str, ...] | None = None,
        on_fallback=None,
        **kwargs,
    ):
        # skip LLM.__init__ which creates an OpenAI client
        self.model = model
        self.api_key = api_key
        self.base_url = base_url
        self.fallback_models = tuple(dict.fromkeys(m.strip() for m in fallback_models or () if m.strip()))
        self.on_fallback = on_fallback
        self.extra = kwargs
        self.total_prompt_tokens = 0
        self.total_completion_tokens = 0
        self.usage_by_purpose: dict[str, dict[str, int]] = {}
        self._usage_lock = threading.Lock()

    @staticmethod
    def _is_transient_error(exc: Exception) -> bool:
        message = str(exc).lower()
        return any(
            keyword in message
            for keyword in ["rate_limit", "timeout", "connection", "500", "502", "503", "504", "529"]
        )

    def _call_with_retry(self, params: dict, max_retries: int = 3):
        """Retry on transient errors with exponential backoff via litellm."""
        import litellm

        params["drop_params"] = True
        if self.api_key:
            params["api_key"] = self.api_key
        if self.base_url:
            params["api_base"] = self.base_url

        for attempt in range(max_retries):
            self._check_cancelled()
            try:
                return _LiteLLMStream(litellm.completion(**params))
            except Exception as e:
                self._check_cancelled()
                if getattr(e, "status_code", None) == 400:
                    raise _our_error(e) from e
                if self._is_transient_error(e) and attempt < max_retries - 1:
                    self._sleep(2 ** attempt)
                else:
                    raise


def _our_error(e: Exception) -> Exception:
    """litellm raises kinds of its own. As ours, so that a parameter or a size is adapted and a lost stream is asked for again."""
    if isinstance(e, APIError):
        return e
    code = getattr(e, "status_code", None)
    if "Timeout" in type(e).__name__:
        return APITimeoutError(str(e))
    if "Connection" in type(e).__name__:
        return APIConnectionError(str(e))
    kind = {400: BadRequestError, 429: RateLimitError}.get(code) or (InternalServerError if isinstance(code, int) and code >= 500 else None)
    return kind(str(e), response=SimpleNamespace(status_code=code)) if kind else e


class _LiteLLMStream:
    """Its stream, with our errors. Not a generator: abort() closes it from another thread."""

    def __init__(self, stream):
        self._stream = stream

    def __iter__(self):
        try:
            yield from self._stream
        except Exception as e:
            raise _our_error(e) from e

    def close(self) -> None:
        close = getattr(self._stream, "close", None)
        if close is not None:
            close()
