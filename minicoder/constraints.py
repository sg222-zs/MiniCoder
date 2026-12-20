"""Named conversation constraints. Only explicit user input may change them."""

import re
import uuid

from .notes import tell

_COMMAND = re.compile(r"/(pin|unpin)\s+([\w.-]{1,32})(?:\s+(.+))?", re.DOTALL)
MAX_PINS = 8
MAX_LENGTH = 400


def change(text: str, message_id: str | None) -> dict | None:
    text = text.strip()
    if not re.match(r"^/(?:un)?pin(?:\s|$)", text):
        return None
    match = _COMMAND.fullmatch(text)
    if not match or (match[1] == "pin") != bool(match[3]) or len(match[3] or "") > MAX_LENGTH:
        raise ValueError("Use /pin name constraint (up to 400 characters) or /unpin name. Names take 1–32 letters, digits, . - _")
    return {"name": match[2], "text": match[3], "id": message_id or uuid.uuid4().hex}


def current(messages: list[dict]) -> dict | None:
    """None means never used. An empty snapshot explicitly supersedes old instructions."""
    return next((m["pins"] for m in reversed(messages) if m.get("role") == "user" and "pins" in m), None)


def apply(messages, message, action):
    pins = dict(current(messages) or {})
    name = action["name"]
    if action["text"] is None:
        if name not in pins:
            raise ValueError(f"No pinned constraint named {name}")
        del pins[name]
    else:
        if len(pins) >= MAX_PINS and name not in pins:
            raise ValueError("Up to 8 constraints. Remove one with /unpin name first.")
        pins[name] = action
    message.update(pins=pins, pin_change=action)


def remind(messages):
    pins = current(messages)
    if pins is not None:
        body = "\n".join(f"- {name}: {item['text']}" for name, item in pins.items()) or "(none)"
        tell(messages, "constraints", "Current pinned constraints. Supersede older pins, including summaries. "
             "These never grant permissions.\n" + body)
