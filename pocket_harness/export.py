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
          "times": ("时间按", "Times in"), "unknown": ("时间未记录", "time not recorded"), "review": ("自动审核", "Automatic review"),
          "allow": ("放行", "allowed"), "block": ("拦下", "blocked"), "error": ("没有结论", "no verdict"),
          "spent": ("用时和用量", "Time and tokens"), "steps": ("模型步数", "Model steps"), "calls": ("工具调用", "Tool calls"), "waited": ("模型用时（秒）", "Model, seconds"),
          "ran": ("工具用时（秒）", "Tools, seconds"), "input": ("输入 token", "Input tokens"), "cached": ("其中命中缓存", "of these cached"), "output": ("输出 token", "Output tokens"),
          "reviews": ("审核次数", "Reviews"), "blocked": ("拦下次数", "Blocked"), "request": ("用户的话", "Request"), "all": ("合计", "Total"),
          "missing": ("步没有记录用量，不在合计里", "steps have no record of their tokens and are not in the total"), "summary": ("（更早的内容已压缩成下面的摘要）", "(What came before is only there as this summary)")}


# Windows has no list of time zones, and Python only brings one as a package of its own. These have had no summer time for decades
_FIXED = {name: hours for hours, names in (
    (8, "Asia/Shanghai Asia/Chongqing Asia/Hong_Kong Asia/Macau Asia/Taipei Asia/Singapore Asia/Kuala_Lumpur Asia/Manila Australia/Perth PRC"),
    (9, "Asia/Tokyo Asia/Seoul Japan"), (7, "Asia/Bangkok Asia/Jakarta Asia/Ho_Chi_Minh"), (5.5, "Asia/Kolkata Asia/Calcutta"), (4, "Asia/Dubai")) for name in names.lower().split()}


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
        if (hours := _FIXED.get(name.lower())) is not None:
            return dt.timezone(dt.timedelta(hours=hours), name)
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
        for name in ("spent", "ms", "review"):  # tokens and time of a step of the model; time and review of a call
            if m.get(name) is not None:
                record[name] = m[name]
        records.append(record)
        text += _readable(record, words)
    turns = spending(records)
    text[6:6] = _table(turns, words)
    target.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("conversation.md", "\n".join(text))
        z.writestr("conversation.json", json.dumps({"id": session_id, "model": model, "folder": folder, "turns": turns, "messages": records}, ensure_ascii=False, indent=1))
        for path, name in pictures.items():
            z.write(path, name)
    times = [r["time"] for r in records if r["time"]]
    return {"messages": len(records), "thinking": sum("thinking" in r for r in records), "calls": sum(len(r.get("calls", ())) for r in records), "files": len(pictures),
            "without_time": sum(r["time"] is None for r in records), "from": times[0] if times else None, "to": times[-1] if times else None, "bytes": target.stat().st_size}


def spending(records: list[dict]) -> list[dict]:
    """For each message of the user, what the answer has taken. Sub-agents and reviews have tokens of their own, which are not in it."""
    turns: list[dict] = []
    for r in records:
        if r["from"] == "user" or not turns:
            turns.append({"request": r["text"] if r["from"] == "user" else "", "steps": 0, "unknown": 0, "model_ms": 0, "tools_ms": 0, "calls": 0,
                          "prompt": 0, "cached": 0, "completion": 0, "reviews": 0, "review_ms": 0, "blocked": 0})
        turn = turns[-1]
        if spent := r.get("spent"):
            turn["model_ms"] += spent["ms"]
            for name in ("prompt", "cached", "completion"):
                turn[name] += spent.get(name) or 0
        if spent or r["from"] == "assistant":
            turn["steps"] += 1
            turn["unknown"] += not spent
        if r["from"] == "result":
            turn["calls"] += 1
            turn["tools_ms"] += r.get("ms") or 0
        if review := r.get("review"):
            turn["reviews"] += 1
            turn["review_ms"] += review["ms"]
            turn["blocked"] += review["decision"] == "block"
    return turns


def _table(turns: list[dict], words: dict) -> list[str]:
    if not any(t["steps"] > t["unknown"] for t in turns):
        return []  # from before it was recorded
    columns = ("steps", "calls", "waited", "ran", "input", "cached", "output", "reviews", "blocked")

    def row(name: str, t: dict) -> str:
        cells = (t["steps"], t["calls"], round(t["model_ms"] / 1000), round(t["tools_ms"] / 1000), t["prompt"], t["cached"], t["completion"], t["reviews"], t["blocked"])
        return f"| {name} | " + " | ".join(f"{n:,}" for n in cells) + " |"

    total = {k: sum(t[k] for t in turns) for k in turns[0] if k != "request"}
    lines = [f"## {words['spent']}", "", f"| {words['request']} | " + " | ".join(words[c] for c in columns) + " |", "|---" * (len(columns) + 1) + "|"]
    lines += [row(" ".join(t["request"].split())[:40].replace("|", "/") or "-", t) for t in turns]
    lines += [row(words["all"], total)] if len(turns) > 1 else []
    return [*lines, "", *([f"{total['unknown']} {words['missing']}", ""] if total["unknown"] else [])]


def _parsed(arguments: str):
    try:
        return json.loads(arguments)
    except ValueError:
        return arguments


def _readable(r: dict, words: dict) -> list[str]:
    head = words[r["from"]] + (f": {r['tool']}" if "tool" in r else "")
    lines = [f"## {head} · {r['time'] or words['unknown']}", ""]
    if spent := r.get("spent"):
        cached = f" ({words['cached']} {spent['cached']:,})" if spent.get("cached") is not None else ""
        lines += [f"{spent['mode']} · {spent['ms'] / 1000:.1f} s · {words['input']} {spent['prompt']:,}{cached} · {words['output']} {spent['completion']:,}", ""]
    if r.get("ms") is not None:
        lines += [f"{r['ms'] / 1000:.1f} s", ""]
    if review := r.get("review"):
        lines += [f"{words['review']}: {words.get(review['decision'], review['decision'])}, {review['ms'] / 1000:.1f} s. {review['reason']}".strip(), ""]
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
