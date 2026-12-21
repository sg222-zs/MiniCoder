"""What this program tells the model in the middle of a conversation.

A model service keeps the beginning of a request in a cache, and a later request that
begins the same costs a fraction. One changed word, and everything after it is paid in
full. So what was sent once is never changed: the system prompt stays as it is from the
first request to the last, and whatever is new (the mode, a goal, recalled memories, a
reminder) is added at the end, as a note:

    {"role": "user", "content": "<harness-note kind=\\"mode\\">\\n# Plan mode\\n...\\n</harness-note>"}

No separate state is needed for what the model has been told: it is in the messages, so
it is also right after a session was resumed, shortened or compacted.

The system prompt says that these notes come from this program. So nobody else may write
one: in web pages, files and output of commands the tag becomes <quoted-harness-note>.
"""

import re

_TAG = re.compile(r"<(\s*/?\s*)(?=harness-note\b)", re.IGNORECASE)
_START = '<harness-note kind="'


def quote(text: str) -> str:
    """Text from elsewhere, so that it cannot pass for a note. Twice does no harm."""
    return _TAG.sub(r"<\1quoted-", text)


def note(kind: str, text: str) -> dict:
    return {"role": "user", "content": f'{_START}{kind}">\n{quote(text)}\n</harness-note>'}


def is_note(message: dict, kind: str = "") -> bool:
    return message.get("role") == "user" and str(message.get("content") or "").startswith(_START + (f'{kind}">' if kind else ""))


def told(messages: list[dict], kind: str) -> str | None:
    """The text of the last note of this kind."""
    for m in reversed(messages):
        if is_note(m, kind):
            return m["content"].split("\n", 1)[1].removesuffix("\n</harness-note>")
    return None


def tell(messages: list[dict], kind: str, text: str, unsaid: str = "") -> None:
    """Add a note, unless the last one of its kind says the same. `unsaid`: what
    holds without any note, so that needs none either."""
    if quote(text) != (told(messages, kind) or quote(unsaid)):
        messages.append(note(kind, text))
