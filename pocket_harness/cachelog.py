"""Why did the service's cache not help? Off, unless MINICODER_CACHE_LOG=1.

A service takes the beginning of a request from its cache if it has seen the same beginning
before. So for each model call one line goes to ~/.minicoder/cache-log.jsonl: how much of the
request had been sent before, where it first differs, and how much the service says it took.
Had it been sent and was not taken, that is the service. Does an old part differ, that is us.

    python evals/cache_log.py      sums the file up

Lengths, hashes, roles and names of tools are written down, never what was said.
"""

import hashlib
import json
import os
import re
import threading
import time
from collections import deque
from itertools import takewhile
from pathlib import Path

FILE = Path.home() / ".minicoder" / "cache-log.jsonl"
_PICTURE = re.compile(r"data:image/[a-z]+;base64,[A-Za-z0-9+/=]+")
_recent: deque = deque(maxlen=8)  # the latest requests: side calls and sub-agents come in between
_lock = threading.Lock()
_mine = threading.local()  # what this thread has sent and has no answer to yet


def on() -> bool:
    return os.environ.get("MINICODER_CACHE_LOG", "0") not in ("", "0")


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:12]


def _parts(params: dict) -> list[tuple[str, str, int]]:
    """The request in the order in which services read it: (what it is, its text, about how many tokens)."""
    from .context import _approx_tokens, estimate_tokens

    parts = []
    for tool in params.get("tools") or ():
        text = json.dumps(tool, ensure_ascii=False)
        parts.append((f"tool {(tool.get('function') or tool).get('name') or tool.get('type')}", text, _approx_tokens(text)))
    for n, message in enumerate(params["messages"]):
        text = _PICTURE.sub(lambda m: _hash(m[0]), json.dumps(message, ensure_ascii=False))
        parts.append((f"message {n} {message.get('role')}", text, estimate_tokens([message])))
    return parts


def _shared(old: list, new: list) -> tuple[int, str | None]:
    """How many tokens both begin with, and which part of the old one is not in the new one any more."""
    same = sum(1 for _ in takewhile(lambda pair: pair[0][1] == pair[1][1], zip(old, new)))
    tokens = sum(p[2] for p in new[:same])
    if same == len(old):
        return tokens, None
    if same < len(new):
        tokens += int(new[same][2] * len(os.path.commonprefix([old[same][1], new[same][1]])) / len(new[same][1]))
        return tokens, f"{old[same][0]} -> {new[same][0]}"
    return tokens, f"{old[same][0]} -> end"


def sent(params: dict) -> None:
    if not on():
        return
    now, parts = time.time(), _parts(params)
    settings = {k: v for k, v in params.items() if k not in ("messages", "tools", "max_tokens", "stream", "stream_options")}
    with _lock:
        found = [(*_shared(old, parts), sum(p[2] for p in old), at) for old, model, at in _recent if model == params["model"]]
        _recent.append((parts, params["model"], now))
    same, differs, before, at = max(found, key=lambda f: (f[0], f[3]), default=(0, None, 0, None))
    _mine.row = {"at": round(now, 1), "process": os.getpid(), "model": params["model"], "settings": _hash(json.dumps(settings, sort_keys=True, default=str)),
                 "gap": None if at is None else round(now - at, 1), "size": sum(p[2] for p in parts), "same": same, "before": before,
                 "differs": differs, "first": _hash("".join(p[1] for p in parts[:1])), "messages": len(params["messages"])}


def answered(purpose: str, prompt: int, cached: int | None, served) -> None:
    """served: the model and the version of the service behind it, if it tells."""
    row, _mine.row = getattr(_mine, "row", None), None
    if row is None:
        return
    scale = prompt / max(1, row["size"])  # what we count is an estimate, what the service counts is not
    row |= {"purpose": purpose, "prompt": prompt, "cached": cached, "served": served, "size": prompt,
            "same": int(row["same"] * scale), "before": int(row["before"] * scale)}
    try:
        FILE.parent.mkdir(parents=True, exist_ok=True)
        with FILE.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    except OSError:
        pass  # it must not get in the way of the conversation
