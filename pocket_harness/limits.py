"""How much a model takes and how much it may write: learned from its own errors.

There is no list to look this up in. /models rarely says it, and behind one name there
can be any model. But a service that refuses a request because of its size names the
number it would accept. So we send what we would like to, read the number out of the
refusal, send again, and remember it:

    ~/.minicoder/limits.json    {"host model": {"output": 8192, "context": 131072, "checked": ...}}

It also keeps which levels of thinking a service has named for a model, and how it is told not to think (`off`), see effort.py.

Two numbers:
- output:  the largest max_tokens, so the longest single reply
- context: everything together, what is sent and the reply
"""

import json
import os
import re
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

FILE = Path.home() / ".minicoder" / "limits.json"
ASK_AGAIN = 7 * 86400  # seconds. A service may raise a limit, and finding out again costs one refused request

# each has been seen at some service: OpenAI, vLLM, Anthropic (two), Qwen, Gemini, Kimi, llama.cpp
_CONTEXT = [re.compile(p) for p in (
    r"maximum context length (?:is|of) (\d+)",
    r"prompt is too long: \d+ tokens > (\d+)",
    r"exceed context limit: \d+ \+ \d+ > (\d+)",
    r"input length should be \[\d+, ?(\d+)\]",
    r"maximum number of tokens allowed \((\d+)\)",
    r"model token limit: ?(\d+)",
    r"context (?:size|length|window)[^\d]{0,30}(\d+)",
)]
_TOO_MUCH = re.compile(r"at most|maximum|\bmax\b|range|less than|large|exceed|<|>|\[\d+, ?\d+\]")


class ContextTooLong(RuntimeError):
    """The request is longer than the model takes. `limit` is what the service has named."""

    def __init__(self, limit: int, message: str):
        super().__init__(message)
        self.limit = limit


def _plain(message: str, model: str) -> str:
    """Without numbers that mean something else: the status, the model's name, digits in an id."""
    text = message.lower()
    if model:
        text = re.sub(rf"(?<!\w){re.escape(model.lower())}(?!\w)", "", text)
    text = re.sub(r"error code: \d+", "", text)
    text = re.sub(r"(?<=\d),(?=\d{3}\b)", "", text)  # 8,192
    return re.sub(r"\b(?=\w*[a-z])\w*\d\w*\b|\b\w+(?:-\w+){2,}\b", "", text)


def context_in(message: str, model: str = "") -> int | None:
    """The context length that an error message names, if it is about that."""
    text = _plain(message, model)
    for pattern in _CONTEXT:
        if (found := pattern.search(text)) and int(found.group(1)) >= 1000:
            return int(found.group(1))
    return None


def output_in(message: str, asked: int, model: str = "") -> int | None:
    """The largest max_tokens that an error message names, if `asked` was too much."""
    text = _plain(message, model)
    if not re.search(r"max_(completion_|output_)?tokens|(output|completion) tokens", text):
        return None
    text = re.sub(r"max_(completion_|output_)?tokens", "", text)
    numbers = [n for n in map(int, re.findall(r"\d+", text)) if 256 <= n < asked]
    return max(numbers) if numbers and _TOO_MUCH.search(text) else None


def recall(key: str, known: dict | None = None) -> dict:
    """What is known about this model, {} if nothing or nothing recent. known: the file, if it was read before."""
    entry = (read_json(FILE) if known is None else known).get(key)
    if not isinstance(entry, dict) or not isinstance(entry.get("checked"), (int, float)) or time.time() - entry["checked"] > ASK_AGAIN:
        return {}
    found = {name: entry[name] for name in ("output", "context") if isinstance(entry.get(name), int) and entry[name] > 0}
    if isinstance(entry.get("off"), str):
        found["off"] = entry["off"]
    return {**found, "efforts": entry["efforts"]} if isinstance(entry.get("efforts"), list) else found


def remember(key: str, **found) -> None:
    remember_all({key: found})


def remember_all(models: dict[str, dict]) -> None:
    if models:
        known = read_json(FILE)
        write_json(FILE, {**known, **{key: {**recall(key, known), **found, "checked": int(time.time())} for key, found in models.items()}})


def key_of(endpoint: str, model: str) -> str:
    """Under what name something about a model is kept: another service may have another one."""
    return f"{urlsplit(endpoint or '').hostname or ''} {model}".strip()


# -- small files with what we have found out, also for vision.py ------------------------------


def read_json(file: Path) -> dict:
    try:
        known = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return known if isinstance(known, dict) else {}


def write_json(file: Path, known: dict) -> None:
    try:
        file.parent.mkdir(parents=True, exist_ok=True)
        temporary = file.with_suffix(f".{os.getpid()}-{threading.get_ident()}.tmp")  # sub-agents write from several threads
        temporary.write_text(json.dumps(known, indent=2) + "\n", encoding="utf-8")
        os.replace(temporary, file)
    except OSError:
        pass  # found out again next time
