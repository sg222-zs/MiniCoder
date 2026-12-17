"""The services that models come from: several can be kept, one is in use.

    ~/.minicoder/providers.json      {"active": id, "providers": [...]}, without keys
    ~/.minicoder/credentials.json    {id: key}, readable by the user only

Only the web server writes the second file. The desktop window keeps the keys in the
keychain of the system and hands them to the Host, see desktop/src/keychain.rs. No
method returns a key.

A key and the address it is sent to belong together. So a key is dropped when its
address becomes another one, and a test sends a key that is already saved only
to the address it was saved for.

A service that the environment names (MINICODER_API_KEY and so on) is in the list
too, as ENVIRONMENT. It is in use until the user chooses another one. Nobody can
change the variables from here, so to edit it means to save a copy that takes its
place, and to delete it means to leave it out (`hidden`), which can be undone.

Which models there are is for the service to say: probe() asks it for /models, which
also shows that the address and the key are right.
"""

import contextlib
import json
import os
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit

from .. import effort, limits
from ..anthropic_api import auth_headers, httpx
from ..config import Config

FILE = Path.home() / ".minicoder" / "providers.json"
KEYS = Path.home() / ".minicoder" / "credentials.json"
ENVIRONMENT = "environment"
OPENAI = "https://api.openai.com/v1"
PROTOCOLS = ("openai", "anthropic")
AUTHS = ("bearer", "x-api-key")
# text fields, in the order of the form. `endpoint` is the address that answered
TEXTS = ("name", "supplier", "base_url", "remark", "model", "endpoint")
MAX_CONTEXT = 10_000_000  # tokens, more is a slip of the finger
MAX_MODELS = 1000
KEY_NAMES = ("MINICODER_API_KEY", "OPENAI_API_KEY", "DEEPSEEK_API_KEY")


class ProviderError(ValueError):
    """With a text for the user, in the language of the page."""


# -- what is saved ---------------------------------------------------------------------


def read() -> dict:
    try:
        stored = json.loads(FILE.read_text(encoding="utf-8"))
        found = [_checked(p) for p in stored["providers"] if isinstance(p, dict) and isinstance(p.get("id"), str)]
        active = stored.get("active")
    except (OSError, ValueError, KeyError, TypeError):
        return {"active": None, "hidden": False, "providers": []}
    return {"active": active if isinstance(active, str) else None, "hidden": stored.get("hidden") is True, "providers": found}


def write(store: dict) -> None:
    _replace(FILE, store)


def from_environment() -> dict | None:
    """The service that the variables of this process describe, with its key."""
    key = next((os.environ[name] for name in KEY_NAMES if os.environ.get(name)), None)
    address = os.environ.get("MINICODER_BASE_URL") or os.environ.get("OPENAI_BASE_URL")
    if not key:
        return None
    protocol = os.environ.get("MINICODER_PROTOCOL", "openai")
    return {
        "id": ENVIRONMENT, "name": "环境变量", "supplier": "", "remark": "由启动 MiniCoder 的终端设置",
        "protocol": protocol if protocol in PROTOCOLS else "openai",
        "auth": os.environ.get("MINICODER_AUTH") or ("x-api-key" if protocol == "anthropic" else "bearer"),
        "base_url": address or OPENAI, "endpoint": address or OPENAI,
        "model": os.environ.get("MINICODER_MODEL") or Config.model, "models": [], "key": key,
        "context": int(context) if (context := os.environ.get("MINICODER_MODEL_CONTEXT", "").strip()).isdecimal() else None,
    }


def choose(store: dict, wanted: str | None = None) -> dict | None:
    """The service to use: the wanted one, the one in use, or what there is."""
    found = {p["id"]: p for p in store["providers"]}
    environment = None if store["hidden"] else from_environment()
    if environment:
        found = {ENVIRONMENT: environment, **found}
    return found.get(wanted) or found.get(store["active"]) or next(iter(found.values()), None)


def save(provider: dict, key: str | None, keys: dict[str, str]) -> dict:
    """Add one or change one. Returns it. `keys` are those known so far; the
    caller puts the new one, or the absence of one, where it belongs."""
    if not isinstance(provider, dict):
        raise ProviderError("配置格式不对")
    store = read()
    before = next((p for p in store["providers"] if p["id"] == provider.get("id")), None)
    made = _checked({**(before or {}), **provider, "id": before["id"] if before else f"p_{uuid.uuid4().hex[:12]}"})
    if not made["name"]:
        raise ProviderError("请填写配置名称")
    if not made["base_url"]:
        raise ProviderError("请填写上游请求地址")
    if before and not key and keys.get(before["id"]) and origin(before["base_url"]) != origin(made["base_url"]):
        raise ProviderError("请求地址换成了另一个网站，请重新填写 API Key。原来的 key 不会发给新地址。")
    if not before and not key:
        raise ProviderError("请填写 API Key")
    if before and before["base_url"] != made["base_url"] and provider.get("endpoint") in (None, before["endpoint"]):
        made["endpoint"] = ""
    made["endpoint"] = made["endpoint"] or addresses(made["base_url"], made["protocol"])[0]
    if origin(made["endpoint"]) != origin(made["base_url"]):
        raise ProviderError("实际请求地址和填写的地址不一致")
    if made["model"] not in made["models"]:
        made["model"] = made["models"][0] if made["models"] else made["model"]
    store["providers"] = [made if p is before else p for p in store["providers"]] if before else [*store["providers"], made]
    write(store)
    return made


def remove(provider_id: str) -> None:
    store = read()
    store["providers"] = [p for p in store["providers"] if p["id"] != provider_id]
    if store["active"] == provider_id:
        store["active"] = None
    write(store)


def hide_environment(hidden: bool) -> None:
    store = read()
    active = None if hidden and store["active"] == ENVIRONMENT else store["active"]
    write({**store, "active": active, "hidden": hidden})


def activate(provider_id: str) -> None:
    store = read()
    if provider_id != ENVIRONMENT and provider_id not in {p["id"] for p in store["providers"]}:
        raise ProviderError("没有这个配置")
    write({**store, "active": provider_id})


def set_models(provider_id: str, endpoint: str, models: list[str]) -> None:
    store = read()
    for p in store["providers"]:
        if p["id"] == provider_id:
            p |= {"endpoint": endpoint, "models": models}
            if p["model"] not in models:
                p["model"] = models[0] if models else ""
    write(store)


def _checked(provider: dict) -> dict:
    made = {"id": provider["id"], "protocol": provider.get("protocol", "openai"), "auth": provider.get("auth", "bearer")}
    for name in TEXTS:
        value = provider.get(name) or ""
        if not isinstance(value, str) or len(value) > 2000 or not value.replace("\n", "").replace("\t", "").isprintable():
            raise ProviderError(f"{name} 的内容不对")
        made[name] = value.strip()
    if made["protocol"] not in PROTOCOLS or made["auth"] not in AUTHS:
        raise ProviderError("不认识的协议")
    for name in ("base_url", "endpoint"):
        if made[name]:
            origin(made[name])  # raises
    models = provider.get("models") or []
    if not isinstance(models, list) or not all(isinstance(m, str) and m.strip() for m in models):
        raise ProviderError("模型列表的内容不对")
    context = provider.get("context")  # None: the service will tell, see limits.py
    if context is not None and (type(context) is not int or not 1000 <= context <= MAX_CONTEXT):
        raise ProviderError("上下文长度要填 1000 以上的整数，不确定就留空")
    made["context"] = context
    made["models"] = list(dict.fromkeys(m.strip() for m in models))[:MAX_MODELS]
    return made


def origin(address: str) -> tuple:
    try:
        parts = urlsplit(address)
        found = parts.scheme, parts.hostname, parts.port or {"http": 80, "https": 443}.get(parts.scheme)
    except ValueError:
        found = None, None, None
    if found[0] not in ("http", "https") or not found[1] or parts.username is not None:
        raise ProviderError("请求地址要以 http:// 或 https:// 开头")
    return found


# -- keys in a file, for the web server ---------------------------------------------------


def load_keys() -> dict[str, str]:
    try:
        stored = json.loads(KEYS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in stored.items() if isinstance(v, str)} if isinstance(stored, dict) else {}


def store_keys(keys: dict[str, str]) -> None:
    _replace(KEYS, keys)


def _replace(file: Path, content) -> None:
    file.parent.mkdir(parents=True, exist_ok=True)
    temporary = file.with_name(f".{file.name}.{uuid.uuid4().hex}.tmp")
    try:
        # private from the first byte on, not after it has been written
        with os.fdopen(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as f:
            f.write(json.dumps(content, ensure_ascii=False, indent=2) + "\n")
        os.replace(temporary, file)
    finally:
        temporary.unlink(missing_ok=True)


# -- asking the service --------------------------------------------------------------------


def addresses(base_url: str, protocol: str) -> list[str]:
    """Where the API may be, for what people type: with or without /v1, a slash
    at the end, or the whole path of a request. The most likely one first."""
    base = base_url.split("?")[0].split("#")[0].rstrip("/")
    for ending in ("/chat/completions", "/messages", "/models"):
        base = base.removesuffix(ending)
    versioned = base.rsplit("/", 1)[-1]
    if versioned[:1] == "v" and versioned[1:2].isdigit():
        return [base]
    if protocol == "anthropic":
        return [f"{base}/v1"]
    return [f"{base}/v1", base] if not urlsplit(base).path else [base, f"{base}/v1"]


def probe(provider: dict, key: str) -> dict:
    """Ask for the models. Raises ProviderError with the reason if that fails."""
    provider = _checked({"id": "", **provider})
    if not provider["base_url"]:
        raise ProviderError("请填写上游请求地址")
    if not key or not key.isascii() or not key.isprintable():
        raise ProviderError("请填写 API Key" if not key else "API Key 里有不该有的字符，请重新复制")
    headers = auth_headers(key, provider["protocol"], provider["auth"])
    problem = None
    # no redirects: the key is for this address, not for where it points
    with httpx.Client(headers=headers, timeout=httpx.Timeout(25, connect=10)) as http:
        for endpoint in addresses(provider["base_url"], provider["protocol"]):
            began = time.monotonic()
            try:
                models = _models(http, endpoint, provider["protocol"])
            except ProviderError as e:
                problem = problem or e
                if getattr(e, "final", False):
                    break
                continue
            return {"endpoint": endpoint, "models": models, "ms": int((time.monotonic() - began) * 1000)}
        if provider["model"]:  # some services have no list, but answer
            for endpoint in addresses(provider["base_url"], provider["protocol"]):
                began = time.monotonic()
                with contextlib.suppress(ProviderError):
                    _say_hi(http, endpoint, provider)
                    return {"endpoint": endpoint, "models": list(dict.fromkeys([provider["model"], *provider["models"]])),
                            "ms": int((time.monotonic() - began) * 1000)}
    raise problem


def _models(http: httpx.Client, endpoint: str, protocol: str) -> list[str]:
    body = _send(http, "GET", f"{endpoint}/models" + ("?limit=1000" if protocol == "anthropic" else ""))
    listed = body.get("data") if isinstance(body, dict) else body
    listed = [m for m in listed if isinstance(m, dict) and isinstance(m.get("id"), str)] if isinstance(listed, list) else []
    # some say how long their models can think
    limits.remember_all({limits.key_of(endpoint, m["id"]): {"efforts": levels} for m in listed if (levels := effort.advertised(m)) is not None})
    names = [m["id"] for m in listed]
    names = [n.removeprefix("models/") for n in names if n.strip()]
    if not names:
        raise ProviderError("连上了，但没有返回模型列表。可以手动填写模型名称再测试。")
    return sorted(dict.fromkeys(names))[:MAX_MODELS]


def _say_hi(http: httpx.Client, endpoint: str, provider: dict) -> None:
    path = "messages" if provider["protocol"] == "anthropic" else "chat/completions"
    _send(http, "POST", f"{endpoint}/{path}",
          json={"model": provider["model"], "max_tokens": 16, "messages": [{"role": "user", "content": "hi"}]})


def _send(http: httpx.Client, method: str, url: str, **more):
    try:
        response = http.request(method, url, **more)
    except httpx.TimeoutException:
        raise _final("连接超时，请检查地址和网络") from None
    except (httpx.HTTPError, httpx.InvalidURL) as e:
        raise _final(f"连接不上：{e or type(e).__name__}") from None
    status = response.status_code
    if status in (401, 403):
        raise _final(f"API Key 不对，或者没有权限（{status}）{_reason(response)}")
    if status == 429:
        raise _final(f"请求太频繁，或者额度用完了（429）{_reason(response)}")
    if status != 200:
        raise ProviderError(f"服务返回了 {status}{_reason(response)}")
    try:
        return response.json()
    except ValueError:
        raise ProviderError("这个地址返回的不是 API 的内容，请检查是不是填成了网站首页") from None


def _final(text: str) -> ProviderError:
    """Another path on the same server would not change it."""
    error = ProviderError(text)
    error.final = True
    return error


def _reason(response: httpx.Response) -> str:
    try:
        error = response.json().get("error")
        text = error.get("message") if isinstance(error, dict) else error
    except (ValueError, AttributeError):
        return ""
    return f"：{text[:200]}" if isinstance(text, str) and text else ""
