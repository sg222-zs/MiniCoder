"""Making room when a conversation gets too long for the model.

Every change to what was sent before costs money: the service's cache ends there, and
all that follows is paid in full (see notes.py). So nothing is touched until 80% of the
context are full, and then enough is done at once to get below 50%:

  1. Old tool results are replaced by one line. The model can call the tool again. The
     latest ones, loaded skills and what the user wrote stay as they are.
  2. If that is not enough, the model writes a summary of everything so far. It replaces
     all but the last steps. The request for it is the conversation itself with one more
     message at the end, so it is read from the cache as well.

What the summary may not lose is put back without asking a model: the user's own words and
the loaded skills here, the mode, the goal and the task list in agent.py.
"""

from __future__ import annotations

import functools
import json
import math
import re
from typing import TYPE_CHECKING

from .attachments import document_texts, images, typed_text
from .background import is_notice
from .notes import is_note, note

if TYPE_CHECKING:
    from .llm import LLM

_CJK_RE = re.compile(r"[一-鿿㐀-䶿豈-﫿　-〿＀-･]")
# a 2000 x 1400 picture was billed as 1044 tokens by DeepSeek; others count a little more
IMAGE_TOKENS = 1200
_SYMBOL_RE = re.compile(r"[^\w\s]")


@functools.lru_cache(maxsize=4096)  # every request counts the whole conversation again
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


def context_usage(messages: list[dict]) -> dict:
    """Break down the message buffer using the compactor's token estimate."""
    counts = dict.fromkeys(("dialogue", "summary", "tool_calls", "tool_results", "other"), 0)
    by_role = {"user": "dialogue", "assistant": "dialogue", "tool": "tool_results"}
    summary_end = 2 if ContextManager.has_summary_prefix(messages) else 0
    unestimated = 0
    for index, message in enumerate(messages):
        content = message.get("content")
        if isinstance(content, str):
            component = "summary" if index < summary_end else by_role.get(message.get("role"), "other")
            counts[component] += _approx_tokens(content) + _attached_tokens(message)
        elif content is not None:
            unestimated += 1
        if calls := message.get("tool_calls"):
            counts["tool_calls"] += _approx_tokens(str(calls)) + _approx_tokens(message.get("reasoning_content") or "")
    return {"estimated_tokens": sum(counts.values()), "by_component": counts,
            "unestimated_content_messages": unestimated}


CLEAN_AT, CLEAN_TO = 0.8, 0.5  # fractions of the context
KEEP_RESULTS = 10  # so many of the latest tool results are never cleared
KEEP_RECENT = 0.2  # of the context: the last steps that a summary leaves alone
USER_WORDS = 20_000  # characters of the user's messages that go along with a summary
CLEARED = "[Result cleared to save space. Call the tool again if you need it.]"

SUMMARY_REQUEST = """\
The conversation is getting too long. Your next message will replace everything before it, so write down
whatever you need to go on without it. Do not call a tool and do not continue the work now. Use these headings:
## Goal - what the user wants in the end
## Limits - everything the user has allowed, forbidden or decided, as exactly as they said it
## Changed files - each path, and what was changed in it
## Findings - what you have learned that is needed later, with paths and names
## Open problems - errors and questions that are not settled
## Next step - what you were doing, and what comes next
If there is an earlier summary above, carry over all of it that still holds."""


class ContextManager:
    def __init__(self, max_tokens: int = 512_000):
        self.max_tokens = max_tokens
        self.overhead = 0  # tokens of the system prompt and the tools, which go along every time
        self._scale = 1.0  # what the service has counted, compared with our estimate

    @property
    def compaction_thresholds(self) -> tuple[int, int]:
        return int(self.max_tokens * CLEAN_AT), int(self.max_tokens * CLEAN_TO)

    def used(self, messages: list[dict]) -> int:
        return int((self.overhead + estimate_tokens(messages)) * self._scale)

    def calibrate(self, messages: list[dict], counted: int) -> None:
        """The service has counted the tokens of a request with these messages."""
        if counted:  # within bounds: some services count strangely
            self._scale = min(2.0, max(0.7, counted / max(1, self.overhead + estimate_tokens(messages))))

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
            changed = self._clear_results(messages, clean_to)
            if self.used(messages) > clean_to:
                changed = self._summarize(messages, llm, system, tools, self.max_tokens * KEEP_RECENT) or changed
        if self.used(messages) > clean_at:
            changed = self._cut_results(messages, clean_at) or changed
        return changed

    # -- 1. old results --------------------------------------------------------------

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
        content = messages[0].get("content")
        if not isinstance(content, str):
            return False
        return any(
            content.startswith(marker + "\n") and messages[1] == {"role": "assistant", "content": ack}
            for marker, ack in ((cls._SUMMARY_MARKER, cls._SUMMARY_ACK), (cls._COLLAPSE_MARKER, cls._COLLAPSE_ACK))
        )

    def _summarize(self, messages: list[dict], llm: LLM | None, system: dict | None, tools: list[dict] | None, room: float) -> bool:
        split = self._recent(messages, room)
        old = messages[:split]
        if estimate_tokens(old) < (300 if room == 0 else self.max_tokens * 0.1):
            return False  # there is hardly anything to gain
        if self.has_summary_prefix(messages) and all(is_note(m, "skill") for m in messages[2:split]):
            return False  # a summary of the summary would only lose something
        try:
            summary = self._ask_for_summary(messages, llm, system, tools)
        except Exception:
            if room == 0:
                raise
            summary = self._extract(old)  # a poorer summary is better than none
        if words := self._user_words(old):
            summary += f"\n\n## What the user wrote, word for word\n{words}"
        messages[:split] = [
            {"role": "user", "content": f"{self._SUMMARY_MARKER}\n{summary}"},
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
    def _ask_for_summary(messages: list[dict], llm: LLM | None, system: dict | None, tools: list[dict] | None) -> str:
        """Raises whatever goes wrong."""
        if llm is None:
            raise RuntimeError("there is no model to write a summary")
        from .llm import purpose  # it imports this module

        with purpose("summary"):
            reply = llm.chat(messages=[*([system] if system else []), *messages, note("summary", SUMMARY_REQUEST)], tools=tools)
        if reply.tool_calls or not (reply.content or "").strip():
            raise RuntimeError("the model wrote no summary")
        return reply.content.strip()

    @classmethod
    def _extract(cls, messages: list[dict]) -> str:
        """Without a model: the summary before this one, file paths and errors."""
        parts, files, errors = [], set(), []
        if cls.has_summary_prefix(messages):
            parts.append(messages[0]["content"].split("\n", 1)[1])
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

    @classmethod
    def _user_words(cls, messages: list[dict]) -> str:
        """The latest messages of the user, oldest first."""
        kept, room = [], USER_WORDS
        for m in reversed(messages[2:] if cls.has_summary_prefix(messages) else messages):
            if m.get("role") != "user" or not isinstance(m.get("content"), str) or is_notice(m):
                continue
            text = typed_text(m)
            text = text if len(text) <= 4000 else f"{text[:4000]} ..."
            room -= len(text)
            if room < 0:
                break
            kept.append(f"- {text}")
        return "\n".join(reversed(kept))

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
