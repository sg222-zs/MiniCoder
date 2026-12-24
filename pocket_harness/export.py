"""A conversation as a file for people: pocket_harness, action export.

Users ask for this in the conversation ("pack this chat, with your thinking and the times of New York").
Without it a model spent 36 calls on reading our own files, and found no times in them (2026-12-24).
"""

import datetime as dt
import json
import re
import zipfile
from pathlib import Path

from .context import ContextManager
from .notes import is_note

_CHINESE = re.compile(r"[\u4e00-\u9fff]")
_WORDS = {"title": ("对话记录", "Conversation"), "user": ("用户", "User"), "assistant": ("助手", "Assistant"), "note": ("程序说明", "Note of the program"),
          "thinking": ("思考过程", "Thinking"), "call": ("调用", "Call"), "result": ("结果", "Result"), "model": ("模型", "Model"), "folder": ("工作目录", "Folder"),
          "times": ("时间按", "Times in"), "unknown": ("时间未记录", "time not recorded"), "summary": ("（更早的内容已压缩成下面的摘要）", "(What came before is only there as this summary)")}


def zone(name: str) -> dt.tzinfo | None:
    """America/New_York, or -05:00. "": that of this computer. Raises ValueError if it is not known."""
    name = name.strip()
    if not name:
        return None
    if found := re.fullmatch(r"(?:UTC|GMT)?\s*([+-])(\d{1,2})(?::?(\d{2}))?", name, re.IGNORECASE):
        minutes = int(found[2]) * 60 + int(found[3] or 0)
        return dt.timezone(dt.timedelta(minutes=minutes if found[1] == "+" else -minutes))
    if name.upper() in ("UTC", "GMT"):
        return dt.UTC if hasattr(dt, "UTC") else dt.timezone.utc
    import zoneinfo

    try:
        return zoneinfo.ZoneInfo(name)
    except (zoneinfo.ZoneInfoNotFoundError, ValueError, OSError):
        raise ValueError(f"the time zone {name!r} is not known on this computer. Give it as hours from UTC, like -05:00, as it is on that day there") from None


def when(message: dict, tz: dt.tzinfo | None) -> str | None:
    at = message.get("at")
    return dt.datetime.fromtimestamp(at, dt.timezone.utc).astimezone(tz).isoformat(sep=" ", timespec="seconds") if isinstance(at, (int, float)) else None


def write(target: Path, messages: list[dict], session_id: str, model: str, folder: str, tz: dt.tzinfo | None) -> dict:
    """The zip file. Returns what is in it, in numbers."""
    first = next((str(m.get("content")) for m in messages if m["role"] == "user" and not is_note(m)), "")
    words = {k: v[0 if _CHINESE.search(first) else 1] for k, v in _WORDS.items()}
    pictures: dict[str, str] = {}  # path -> name in the archive
    records, text = [], [f"# {words['title']}", "", f"- {words['model']}: {model}", f"- {words['folder']}: `{folder}`", f"- {words['times']}: {tz or dt.datetime.now().astimezone().tzname()}", ""]
    if ContextManager.has_summary_prefix(messages):
        text += [words["summary"], ""]
    names = {c["id"]: c["function"]["name"] for m in messages for c in m.get("tool_calls") or []}
    for m in messages:
        kind = "result" if m["role"] == "tool" else "note" if is_note(m) else m["role"]
        time = when(m, tz)
        shown = []
        for a in m.get("attachments") or ():
            path = Path(a.get("path") or "")
            if a.get("path") and path.is_file():
                pictures.setdefault(a["path"], f"files/{path.name}")
                shown.append(pictures[a["path"]])
        record = {"from": kind, "time": time, "text": m.get("content") or ""}
        if m.get("reasoning_content"):
            record["thinking"] = m["reasoning_content"]
        if m.get("tool_calls"):
            record["calls"] = [{"tool": c["function"]["name"], "arguments": _parsed(c["function"]["arguments"])} for c in m["tool_calls"]]
        if kind == "result":
            record["tool"] = names.get(m.get("tool_call_id"), "?")
        if shown:
            record["files"] = shown
        records.append(record)
        text += _readable(record, words)
    target.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("conversation.md", "\n".join(text))
        z.writestr("conversation.json", json.dumps({"id": session_id, "model": model, "folder": folder, "messages": records}, ensure_ascii=False, indent=1))
        for path, name in pictures.items():
            z.write(path, name)
    times = [r["time"] for r in records if r["time"]]
    return {"messages": len(records), "thinking": sum("thinking" in r for r in records), "calls": sum(len(r.get("calls", ())) for r in records), "files": len(pictures),
            "without_time": sum(r["time"] is None for r in records), "from": times[0] if times else None, "to": times[-1] if times else None, "bytes": target.stat().st_size}


def _parsed(arguments: str):
    try:
        return json.loads(arguments)
    except ValueError:
        return arguments


def _readable(r: dict, words: dict) -> list[str]:
    head = words[r["from"]] + (f": {r['tool']}" if "tool" in r else "")
    lines = [f"## {head} · {r['time'] or words['unknown']}", ""]
    if "thinking" in r:
        lines += [f"<details><summary>{words['thinking']}</summary>", "", _fenced(r["thinking"]), "", "</details>", ""]
    if r["text"]:
        lines += [_fenced(r["text"]) if r["from"] in ("result", "note") else r["text"], ""]
    for call in r.get("calls", ()):
        given = call["arguments"]
        lines += [f"**{words['call']} {call['tool']}**", ""]
        for name, value in given.items() if isinstance(given, dict) else [("", given)]:
            said = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
            lines += [f"- {name}: `{said}`"] if len(said) < 100 and "\n" not in said and "`" not in said else [f"- {name}:", "", _fenced(said), ""]
        lines.append("")
    for file in r.get("files", ()):
        lines += [f"![]({file})" if re.search(r"\.(png|jpe?g|gif|webp)$", file) else f"[{file}]({file})", ""]
    return lines


def _fenced(text: str) -> str:
    fence = "`" * max(3, max((len(run) for run in re.findall(r"`+", text)), default=0) + 1)
    return f"{fence}\n{text}\n{fence}"
