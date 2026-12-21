"""Search the visible path of a single Host log. No cross-session index or file access."""
import itertools
import re
from collections import deque

from ..memory import looks_secret

INPUTS = {"turn_started", "message_added"}
_SENSITIVE = re.compile(
    r"(?i)(?:authorization|cookie|bearer\s|(?:password|passwd|pwd|token|secret|api[-_ ]?key|access[-_ ]?key)"
    r"[\"']?\s*[:=]|[a-z]+://[^/\s]+@|-----BEGIN .*PRIVATE KEY|\beyJ[\w-]+\.[\w-]+\.|"
    r"\b(?:gh[pousr]_|github_pat_|sk-|xox[baprs]-)[\w-]+|(?:密码|口令|密钥)\s*[:：=是为])"
)


def visible(events):
    """Apply each rewind at its original point, including steering within a turn."""
    kept, starts = [], []
    for e in events:
        kind = e["type"]
        if kind == "rewound":
            n = e.get("turns")
            if type(n) is not int or not 0 < n <= len(starts):
                kept.clear()
                starts.clear()
            else:
                del kept[starts[-n]:]
                del starts[-n:]
        else:
            if kind in INPUTS:
                starts.append(len(kept))
            kept.append(e)
    return kept


def _joined(events):
    """Stream adjacent text as one unit so split tokens cannot escape filtering."""
    for is_text, group in itertools.groupby(events, key=lambda e: e["type"] == "text_delta"):
        if not is_text:
            yield from group
            continue
        chunks = list(group)
        yield {**chunks[-1], "text": "".join(e["text"] for e in chunks)}


def sensitive(body):
    return _SENSITIVE.search(body) or looks_secret(body)


def records(events, task_id):
    """Only public user/assistant text and successful output. Never arguments or reasoning."""
    active = False
    for pos, e in enumerate(_joined(events), 1):
        kind = e["type"]
        if kind == "turn_started":
            scope = e.get("task_scope")
            if e.get("task"):
                scope = e["task"]["id"]
            active = scope == task_id
        if not active:
            continue
        if kind in INPUTS:
            source, body = "user", e.get("text")
        elif kind == "text_delta":
            source, body = "assistant", e.get("text")
        elif kind == "tool_finished" and e.get("status") == "ok" and e.get("name") not in ("history_search", "tool_search"):
            source, body = "tool", e.get("result")
        else:
            continue
        if not isinstance(body, str) or not body or sensitive(body):
            continue  # omit the entire event, including multiline credentials, before matching
        yield {"event": e.get("seq", pos), "source": source, "text": body}


def search(events, task_id, arguments, past=(), secrets=()):
    if not isinstance(arguments, dict) or set(arguments) - {"query", "limit"}:
        raise ValueError("Invalid history request")
    query, limit = arguments.get("query"), arguments.get("limit", 3)
    if not isinstance(query, str) or not 1 <= len(query.strip()) <= 120 or type(limit) is not int or not 1 <= limit <= 5:
        raise ValueError("History search requires a literal query (1–120 characters) and limit (1–5)")
    needle = re.compile(re.escape(query.strip()), re.IGNORECASE)
    found = deque(maxlen=limit)
    rows = records(visible(events), task_id)
    for row in itertools.chain(past if task_id is None else (), rows):
        body = row["text"]
        if any(key and key in body for key in secrets):
            continue
        if match := needle.search(body):
            start = max(0, match.start() - 120)
            found.appendleft({"source": row["source"], "event": row["event"],
                              **({"origin": "ancestor"} if "origin" in row else {}),
                              "text": " ".join(body[start:start + 400].split())})
    return list(found)
