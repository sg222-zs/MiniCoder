"""Short names for the unreadable part of long addresses, between us and the model.

A link of Google News holds more than 200 random characters. A model has to write them one by one: for
seconds nothing else comes, each link costs some 150 tokens, and one wrong character breaks it. They tell the model
nothing, so it gets a name in their place, https://news.google.com/rss/articles/~k3f9a2q1?oc=5, and what
it writes is put back at once. So this is known only here and in llm.py: the history, the tools, the
files and the page have the real address.

The name comes from the characters themselves. So a message always looks the same to the service, which
keeps its cache, and nothing has to be stored.
"""

import base64
import hashlib
import re

LONG = 80  # characters. Shorter ones are not worth it
_ADDRESS = re.compile(r"https?://[^\s\"'<>\\()\[\]]{" + str(LONG) + ",}")
_PART = re.compile(r"[\w-]{" + str(LONG) + ",}", re.ASCII)
_NAME = re.compile(r"~[a-z2-7]{8}(?![a-z2-7])")
_BEGUN = re.compile(r"~[a-z2-7]{0,8}$")


def _random(part: str) -> bool:
    """Not a headline-with-hyphens, which does tell something."""
    return all(re.search(kind, part) for kind in ("[a-z]", "[A-Z]", "[0-9]"))


def _shorten(text: str, names: dict[str, str]) -> str:
    def name(match: re.Match) -> str:
        part = match[0]
        if not _random(part):
            return part
        short = "~" + base64.b32encode(hashlib.sha256(part.encode()).digest())[:8].decode().lower()
        return short if names.setdefault(short, part) == part else part

    return _ADDRESS.sub(lambda m: _PART.sub(name, m[0]), text) if "://" in text else text


def shorten(messages: list[dict]) -> tuple[list[dict], dict[str, str]]:
    """The messages as the model gets them, and what the names stand for. What the user wrote stays as it is."""
    names: dict[str, str] = {}
    out = []
    for message in messages:
        if message.get("role") in ("tool", "assistant"):
            new = {k: _shorten(message[k], names) for k in ("content", "reasoning_content") if isinstance(message.get(k), str)}
            if calls := message.get("tool_calls"):
                new["tool_calls"] = [{**c, "function": {**c["function"], "arguments": _shorten(c["function"]["arguments"] or "", names)}} for c in calls]
            if any(new[k] != message[k] for k in new):
                message = {**message, **new}
        out.append(message)
    return out, names


def restore(text: str, names: dict[str, str]) -> str:
    return _NAME.sub(lambda m: names.get(m[0], m[0]), text) if names else text


class Restoring:
    """restore() for a text that comes in pieces: keeps back what may be the beginning of a name."""

    def __init__(self, names: dict[str, str]):
        self._names, self._kept = names, ""

    def add(self, piece: str) -> str:
        if not self._names:
            return piece
        text = self._kept + piece
        begun = _BEGUN.search(text)
        self._kept = begun[0] if begun else ""
        return restore(text[:begun.start()] if begun else text, self._names)

    def rest(self) -> str:
        text, self._kept = self._kept, ""
        return restore(text, self._names)
