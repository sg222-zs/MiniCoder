"""Making room when a conversation gets too long for the model.

Every change to what was sent before costs money: the service's cache ends there, and
all that follows is paid in full (see notes.py). So nothing is touched until 80% of the
context are full, and then enough is done at once to get below 50%:

  1. The thinking of older steps is emptied, then old tool results are replaced by one line,
     if that is enough. What a model thought on the way matters less than what it found;
     the field stays, empty, since DeepSeek wants it with every step. The model can call a
     tool again. The latest steps, loaded skills and what the user wrote stay as they are.
  2. Otherwise summarize only the prefix being replaced, as it was sent before: then the
     request for the summary is read from the cache, and the summary sees the old results.
     The retained suffix can be rewound or branched away later and must not leak through
     the summary. The summary is kept short for the window, and a new one is only written
     when enough has happened since the last: in a small window a summary of a summary
     after every few steps costs more than it saves.

What the summary may not lose is put back without asking a model: the user's own words and
the loaded skills here, the mode, the goal and the task list in agent.py.
"""

from __future__ import annotations

import functools
import json
import math
import re
from typing import TYPE_CHECKING

from . import constraints
from .attachments import document_texts, images, typed_text
from .background import is_notice
from .notes import is_note, note

if TYPE_CHECKING:
    from .llm import LLM

_CJK_RE = re.compile(r"[一-鿿㐀-䶿豈-﫿　-〿＀-･]")
# a 2000 x 1400 picture was billed as 1044 tokens by DeepSeek; others count a little more
IMAGE_TOKENS = 1200
_SYMBOL_RE = re.compile(r"[^\w\s]")


@functools.lru_cache(maxsize=256)  # the same result is counted by its tool, by outputs.py and here
def _approx_tokens(text: str) -> int:
    """Rough token count: CJK ~1.5 chars/token, symbol-dense code ~2.8,
    other prose ~3.4. Flat 3-chars counting reads a Chinese-heavy session at
    half its real size, so compression would trigger too late; round up."""
    cjk = len(_CJK_RE.findall(text))
    rest = len(text) - cjk
    dense = rest > 0 and len(_SYMBOL_RE.findall(text)) / len(text) > 0.25
    return math.ceil(cjk / 1.5) + int(rest / (2.8 if dense else 3.4))


def _attached_tokens(message: dict) -> int:
    return IMAGE_TOKENS * len(images(message)) + sum(map(_approx_tokens, document_texts(message)))


def estimate_tokens(messages: list[dict]) -> int:
    total = 0
    for m in messages:
        content = m.get("content")
        if isinstance(content, list):  # as sent to the API, see attachments.to_api
            total += sum(_approx_tokens(part["text"]) if part["type"] == "text" else IMAGE_TOKENS for part in content)
        elif content:
            total += _approx_tokens(content) + _attached_tokens(m)
        if m.get("tool_calls"):
            total += _approx_tokens(str(m["tool_calls"]))
        total += _approx_tokens(m.get("reasoning_content") or "")  # some models get their thinking back, see llm.py
    return total


CLEAN_AT, CLEAN_TO = 0.8, 0.5  # fractions of the context
KEEP_RESULTS = 10  # so many of the latest tool results are never cleared
KEEP_THOUGHTS = 4  # so many of the latest replies keep their thinking
KEEP_RECENT = 0.2  # of the room for messages: the last steps that a summary leaves alone
SUMMARY_SHARE, SUMMARY_MIN, SUMMARY_MAX = 0.12, 400, 4000  # tokens of a summary, of the room for messages
USER_WORDS = 20_000  # characters of the user's messages that go along with a summary
USER_HEADING = "\n\n## What the user wrote, word for word\n"
CLEARED = "[Result cleared to save space. Call the tool again if you need it.]"

SUMMARY_REQUEST = """\
The conversation is getting too long. Your next message will replace everything before it, so write down
whatever you need to go on without it. Do not call a tool and do not continue the work now. Use these headings:
## Goal - what the user wants in the end
## Limits - everything the user has allowed, forbidden or decided, as exactly as they said it
## Next step - what you were doing, and what comes next
## Changed files - each path, and what was changed in it
## Open problems - errors and questions that are not settled
## Findings - what you have learned that is needed later, with paths and names
If there is an earlier summary above, carry over all of it that still holds.
Keep it under about {limit} tokens: short where little is needed, exact where it matters."""


class ContextManager:
    def __init__(self, max_tokens: int = 512_000):
        self.max_tokens = max_tokens
        self.overhead = 0  # tokens of the system prompt and the tools, which go along every time
        self._scale = 1.0  # what the service has counted, compared with our estimate
        self._counted: dict[int, tuple[dict, int]] = {}  # id -> (message, tokens), see _count()

    @property
    def compaction_thresholds(self) -> tuple[int, int]:
        return int(self.max_tokens * CLEAN_AT), int(self.max_tokens * CLEAN_TO)

    @property
    def room(self) -> int:
        """Tokens left for messages after the system prompt and the tools."""
        return max(self.max_tokens - self.overhead, self.max_tokens // 4)

    @property
    def summary_tokens(self) -> int:
        return max(SUMMARY_MIN, min(SUMMARY_MAX, int(self.room * SUMMARY_SHARE)))

    def _count(self, messages: list[dict]) -> int:
        """estimate_tokens(), several times for every request. A message is replaced, never changed, so what
        was counted once holds, and a long conversation costs as little as its new messages."""
        known, counted = self._counted, {}
        for m in messages:
            found = known.get(id(m))
            counted[id(m)] = found if found is not None and found[0] is m else (m, estimate_tokens([m]))
        if messages:
            self._counted = counted  # what is not in the conversation any more is let go
        return sum(counted[id(m)][1] for m in messages)

    def used(self, messages: list[dict]) -> int:
        return int((self.overhead + self._count(messages)) * self._scale)

    def calibrate(self, messages: list[dict], counted: int) -> None:
        """The service has counted the tokens of a request with these messages."""
        if counted:  # within bounds: some services count strangely
            self._scale = min(2.0, max(0.7, counted / max(1, self.overhead + self._count(messages))))

    def maybe_compress(self, messages: list[dict], llm: LLM | None = None, system: dict | None = None,
                       tools: list[dict] | None = None, force: bool = False) -> bool:
        """Make room if it is needed, or if the user asks for it (force). True if anything was changed.
        system, tools: those of the conversation, so that the request for a summary is like its others.
        With force there is no need to hurry: if the model writes no summary, that is raised as an
        error, and the conversation stays as it is."""
        clean_at, clean_to = self.compaction_thresholds
        if not force and self.used(messages) <= clean_at:
            return False
        if force:  # at once, so that the model can still read the old results
            changed = self._summarize(messages, llm, system, tools, 0)
        else:
            trial = list(messages)
            changed = self._clear_thinking(trial, clean_to)
            if self.used(trial) > clean_to:
                changed = self._clear_results(trial, clean_to) or changed
            if self.used(trial) <= clean_to:
                messages[:] = trial
            else:  # a summary is needed anyway: ask for it before anything is changed
                changed = self._summarize(messages, llm, system, tools, self.room * KEEP_RECENT)
                if self.used(messages) > clean_to:
                    changed = self._clear_results(messages, clean_to) or changed
        if self.used(messages) > clean_at:
            changed = self._cut_results(messages, clean_at) or changed
        return changed

    # -- 1. old thinking, old results --------------------------------------------------

    def clear_thinking(self, messages: list[dict]) -> bool:
        """Of all but the latest replies, at a moment when nothing is in the service's cache."""
        return self._clear_thinking(messages, 0)

    def _clear_thinking(self, messages: list[dict], target: int) -> bool:
        replies = [i for i, m in enumerate(messages) if m.get("role") == "assistant" and m.get("reasoning_content")]
        changed, used = False, self.used(messages)
        for i in replies[:-KEEP_THOUGHTS] if len(replies) > KEEP_THOUGHTS else []:
            if used <= target:
                break
            before = estimate_tokens([messages[i]])
            messages[i] = {**messages[i], "reasoning_content": ""}
            used -= int((before - estimate_tokens([messages[i]])) * self._scale)
            changed = True
        return changed

    def _clear_results(self, messages: list[dict], target: int) -> bool:
        changed = False
        used = self.used(messages)
        for i, tool in _results(messages)[:-KEEP_RESULTS]:
            if used <= target:
                break
            before = estimate_tokens([messages[i]])
            if tool == "load_skill" or before < 100:
                continue
            messages[i] = {k: v for k, v in messages[i].items() if k != "attachments"} | {"content": CLEARED}
            used -= int((before - estimate_tokens([messages[i]])) * self._scale)
            changed = True
        return changed

    # -- 2. a summary ------------------------------------------------------------------

    _SUMMARY_MARKER = "[Context compressed - conversation summary]"
    _SUMMARY_ACK = "Got it, I have the context from our earlier conversation."
    # how sessions from before have kept the same in some cases
    _COLLAPSE_MARKER = "[Hard context reset]"
    _COLLAPSE_ACK = "Context restored. Continuing from where we left off."

    @classmethod
    def has_summary_prefix(cls, messages: list[dict]) -> bool:
        if len(messages) < 2 or messages[0].get("role") != "user":
            return False
        content, answer = messages[0].get("content"), {k: v for k, v in messages[1].items() if k not in ("at", "spent")}
        if not isinstance(content, str):
            return False
        return any(
            content.startswith(marker + "\n") and answer == {"role": "assistant", "content": ack}
            for marker, ack in ((cls._SUMMARY_MARKER, cls._SUMMARY_ACK), (cls._COLLAPSE_MARKER, cls._COLLAPSE_ACK))
        )

    def _summarize(self, messages: list[dict], llm: LLM | None, system: dict | None, tools: list[dict] | None, room: float) -> bool:
        split = self._recent(messages, room)
        old = messages[:split]
        if estimate_tokens(old) < (300 if room == 0 else self.max_tokens * 0.1):
            return False  # there is hardly anything to gain
        if self.has_summary_prefix(messages) and all(is_note(m, "skill") for m in messages[2:split]):
            return False  # a summary of the summary would only lose something
        new = old[2:] if self.has_summary_prefix(old) else old
        if room and estimate_tokens(new) < 2 * self.summary_tokens:
            return False  # too little since the last summary: results are cut instead, without a model
        try:
            summary = self._ask_for_summary(old, llm, system, tools, self.summary_tokens)
        except Exception:
            if room == 0:
                raise
            summary = self._extract(old)  # a poorer summary is better than none
        head = {"role": "user", "content": f"{self._SUMMARY_MARKER}\n{summary}"}
        through = next((m["source_id"] for m in reversed(old) if m.get("source_id")), None)
        if through:
            head["source_id"] = through
        if (pins := constraints.current(old)) is not None:
            head["pins"] = pins
        if words := self._user_words(old):
            head["content"] += _quoted_words(words)
            # Keep provenance across saves. Never parse an assistant-written
            # heading as evidence of what the user actually said.
            head["user_quotes"] = words
        messages[:split] = [
            head,
            {"role": "assistant", "content": self._SUMMARY_ACK},
            *self._skills(old),
        ]
        return True

    @staticmethod
    def _recent(messages: list[dict], room: float) -> int:
        """Where the last steps begin: at least one, more while they fit into `room`. A
        result stays with the call it belongs to, or the service rejects the request."""
        split = end = len(messages)
        while split > 0:
            split -= 1
            while split > 0 and messages[split].get("role") == "tool":
                split -= 1
            room -= estimate_tokens(messages[split:end])
            if room < 0 and end < len(messages):
                return end
            end = split
        return 0

    @staticmethod
    def _ask_for_summary(messages: list[dict], llm: LLM | None, system: dict | None, tools: list[dict] | None,
                         limit: int) -> str:
        """Raises whatever goes wrong. The request begins like the conversation's own, tools
        included, so the service reads it from its cache. The limit is said; three times that
        only stops a runaway reply. What matters most to go on comes first, so a cut loses least."""
        if llm is None:
            raise RuntimeError("there is no model to write a summary")
        from .llm import purpose  # it imports this module

        with purpose("summary"):
            reply = llm.chat(messages=[*([system] if system else []), *messages,
                                       note("summary", SUMMARY_REQUEST.format(limit=limit))],
                             tools=tools, max_tokens=3 * limit)
        if reply.tool_calls or not (reply.content or "").strip():
            raise RuntimeError("the model wrote no summary")
        return reply.content.strip() + ("\n(cut at the length limit)" if reply.cut_off else "")

    @classmethod
    def _extract(cls, messages: list[dict]) -> str:
        """Without a model: the summary before this one, file paths and errors."""
        parts, files, errors = [], set(), []
        if cls.has_summary_prefix(messages):
            previous = messages[0]["content"].split("\n", 1)[1]
            parts.append(previous.removesuffix(_quoted_words(messages[0].get("user_quotes", []))))
            messages = messages[2:]
        for m in messages:
            text = m.get("content") or ""
            files.update(re.findall(r"[\w./\-]+\.\w{1,5}", text))
            errors += [line.strip()[:150] for line in text.splitlines() if "error" in line.lower()]
        if files:
            parts.append(f"Files touched: {', '.join(sorted(files)[:20])}")
        if errors:
            parts.append(f"Errors seen: {'; '.join(errors[:5])}")
        return "\n".join(parts) or "(no extractable context)"

    def _user_words(self, messages: list[dict]) -> list[str]:
        """Keep the original request and recent corrections in chronological order."""
        words = []
        if self.has_summary_prefix(messages):
            words.extend(messages[0].get("user_quotes", []))
            messages = messages[2:]
        words.extend(typed_text(m) for m in messages if m.get("role") == "user"
                     and isinstance(m.get("content"), str) and not is_notice(m) and "pin_change" not in m)
        words = [w for w in words if w]
        if not words:
            return []
        # Leave space even in small windows. Reserve at least half for updates.
        room = min(USER_WORDS, self.max_tokens // 4)
        limit = min(4000, room // 2 - 3)
        if limit < 16:
            return []

        def excerpt(text):
            if len(text) <= limit:
                return text
            edge = (limit - 5) // 2
            return text[:edge] + " ... " + text[-edge:]

        first = excerpt(words[0])
        room -= len(first) + 3
        recent = []
        for text in reversed(words[1:]):
            part = excerpt(text)
            room -= len(part) + 3
            if room < 0:
                break
            recent.append(part)
        return [first, *reversed(recent)]

    @staticmethod
    def _skills(messages: list[dict]) -> list[dict]:
        """Instructions that were loaded once and still hold."""
        loaded = [note("skill", messages[i]["content"]) for i, tool in _results(messages)
                  if tool == "load_skill" and not messages[i]["content"].startswith("Error")]
        return list({m["content"]: m for m in [*(m for m in messages if is_note(m, "skill")), *loaded]}.values())

    # -- the last resort ------------------------------------------------------------------

    def _cut_results(self, messages: list[dict], target: int) -> bool:
        """The latest results alone are too much for a small context. Each gets its share,
        since a request that is too long would fail again and again."""
        results = {i: estimate_tokens([messages[i]]) for i, _ in _results(messages)}
        if not results:
            return False
        others = self.used(messages) - sum(results.values()) * self._scale
        share = max(500, (target - others) / self._scale / len(results))
        changed = False
        for i, tokens in results.items():
            if tokens > share:
                text = messages[i]["content"]
                messages[i] = {**messages[i], "content": shorten(text, int(len(text) * share / tokens))}
                changed = True
        return changed


def _quoted_words(words: list[str]) -> str:
    return USER_HEADING + "\n".join(f"- {word}" for word in words) if words else ""


def shorten(text: str, limit: int, where: str = "Ask for a smaller part if you need it") -> str:
    """The beginning and the end, about `limit` characters."""
    if len(text) <= limit:
        return text
    head = limit * 2 // 3
    return f"{text[:head]}\n\n... truncated ({len(text)} chars total). {where} ...\n\n{text[len(text) - (limit - head):]}"


def _results(messages: list[dict]) -> list[tuple[int, str]]:
    """(index, tool name) of every tool result."""
    found, names = [], {}
    for i, m in enumerate(messages):
        for call in m.get("tool_calls") or ():
            names[call.get("id")] = call["function"]["name"]  # some services use the same IDs again
        if m.get("role") == "tool":
            found.append((i, names.get(m.get("tool_call_id"), "")))
    return found


def request_overhead(system: str, tools: list[dict]) -> int:
    return _approx_tokens(system) + _approx_tokens(json.dumps(tools, ensure_ascii=False))
