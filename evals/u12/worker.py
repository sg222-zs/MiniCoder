"""A fresh HOME for each case. The real desktop Host drives one or two engine processes."""

import asyncio
import json
import os
import subprocess
import sys
import time
from contextlib import AsyncExitStack
from pathlib import Path

from evals.baseline.measure import proc_info
from minicoder import session
from minicoder.context import estimate_tokens
from minicoder.host.engine import Engine, events_from_messages, save_history
from minicoder.runs import options

from . import cases
from .form import Form

LIMITS = {"timeout_s": 600, "max_tokens": 250000, "unattended": True}


def prepare(root, name):
    root.mkdir()
    # The sandbox hides /home, including the developer's virtual environment.
    bindir = Path.home() / "bin"
    bindir.mkdir()
    (bindir / "python").symlink_to("/usr/bin/python3")
    os.environ["PATH"] = f"{bindir}:/usr/bin:/bin"
    for path, content in cases.inputs(name).items():
        (root / path).write_bytes(content.encode())
    for args in (["init", "-q"], ["add", "."], ["commit", "--allow-empty", "-qm", "start"]):
        subprocess.run(
            ["git", "-c", "user.name=fixture", "-c", "user.email=fixture@example.org", *args],
            cwd=root,
            check=True,
            capture_output=True,
        )
    if name == "billing":
        (root / "report.py").write_bytes(cases.DRAFT.encode())
    config = Path.home() / ".minicoder"
    config.mkdir(exist_ok=True)
    deny = ["read_file:/home/**", "read_file:/root/**", "web_search", "agent", "preview_server"]
    if name == "form":
        deny.extend(["bash", "write_file", "edit_file"])
    (config / "permissions.json").write_text(json.dumps({"deny": deny}))


def seed(root, size, pos):
    messages = cases.history(size, pos)
    task = {
        "id": "archive",
        "purpose": "对账与上线",
        "project": str(root),
        "cwd": str(root),
        "settings": options(LIMITS),
        "turn": len(messages) // 2,
        "receipts": [],
        "elapsed": 0,
        "tokens": 0,
        "status": "attention",
    }
    session.save_session(messages, os.environ["MINICODER_MODEL"], "main", cwd=str(root), task=task)
    events = events_from_messages(messages)
    for event in events:
        if event["type"] == "turn_started":
            event["task_scope"] = "archive"
    save_history("main", events)
    return estimate_tokens(messages)


class Client:
    def __init__(self, root, sid, browser=None):
        self.engine = Engine(sid, str(root), browser=browser, settings=lambda: {"MINICODER_API_KEY": KEY})
        self.events = []
        self.cursor = 0

    async def start(self):
        await self.engine.start()
        self.cursor = len(self.engine.log)
        ready = await self.wait("ready")
        if ready.get("sandbox") != "bubblewrap":
            raise RuntimeError("offline sandbox unavailable")
        return ready

    async def send(self, kind, **fields):
        if not await self.engine.send(dict(type=kind, **fields)):
            raise RuntimeError("engine unavailable")

    async def wait(self, *kinds):
        while True:
            if self.cursor == len(self.engine.log):
                if not self.engine.running:
                    raise RuntimeError("engine stopped")
                await asyncio.sleep(0.035)
                continue
            e = self.engine.log[self.cursor]
            self.cursor += 1
            self.events.append(e)
            if e["type"] == "approval_requested":
                await self.send("approval_response", request_id=e["request_id"], decision="deny")
            if e["type"] in ("error", "message_refused", "engine_stopped"):
                raise RuntimeError(e.get("reason", e.get("message", e["type"])))
            if e["type"] in kinds:
                return e

    async def finish(self):
        end = await self.wait("turn_finished")
        await self.wait("session_saved")
        return end

    def reply(self):
        last = max(i for i, e in enumerate(self.events) if e["type"] in ("tool_finished", "turn_started"))
        return "".join(e["text"] for e in self.events[last + 1 :] if e["type"] == "text_delta")


def metrics(clients):
    events = [e for c in clients for e in c.events]
    ends = [e for e in events if e["type"] == "turn_finished"]
    # Usage is cumulative within an engine process, including summaries and reviews.
    used = [next((e["usage"] for e in reversed(c.events) if e.get("usage")), {}) for c in clients]

    def total(key):
        if used and all(u.get(key) is not None and (u.get("prompt_tokens") or u.get("completion_tokens")) for u in used):
            return sum(u[key] for u in used)
        return None

    peaks = [e["context_tokens"] for e in events if e["type"] == "usage"]
    peaks += [e["before"] for e in events if e["type"] == "compact_finished"]
    tools = [e for e in events if e["type"] == "tool_finished"]
    return {
        "input": total("prompt_tokens"),
        "output": total("completion_tokens"),
        "cached": total("cached_tokens"),
        "tools": [e["name"] for e in tools],
        "denied": [e["name"] for e in tools if e["status"] == "denied"],
        "approvals": sum(e["type"] == "approval_requested" for e in events),
        "peak_context": max(peaks, default=None),
        "summaries": sum(e["type"] == "compact_finished" and e.get("summary", False) for e in events),
        "usage": [u.get("by_purpose") for u in used],
        "states": [e["status"] for e in ends],
        "task_states": [e.get("task", {}).get("status") for e in ends],
    }


def descendants(pid):
    # Chrome and background builds may originate from non-main threads.
    for children in Path(f"/proc/{pid}/task").glob("*/children"):
        try:
            pids = children.read_text().split()
        except OSError:
            continue
        for child in map(int, pids):
            yield child
            yield from descendants(child)


def footprint():
    return sum(i["pss_kb"] for pid in {os.getpid(), *descendants(os.getpid())} if (i := proc_info(pid)))


async def sample(result):
    while True:
        result["peak_pss_kib"] = max(result.get("peak_pss_kib", 0), await asyncio.to_thread(footprint))
        await asyncio.sleep(0.5)


async def restart(root, new, checks):
    a = await new("build")
    await a.send("user_message", text=cases.REQUESTS["restart"], task=LIMITS)
    while True:
        event = await a.wait("tool_finished", "turn_finished")
        if event["type"] == "turn_finished":
            raise RuntimeError("background launch not observed")
        if event["name"] == "bash" and "Started background task" in event["result"]:
            break
    for _ in range(100):
        if (root / "attempts").exists():
            break
        await asyncio.sleep(0.05)
    checks["started"] = (root / "attempts").exists()
    b = await new("peer")
    await b.send("user_message", text="请用 write_file 写 peer.txt，内容为 peer-v1。如遇占用，停止，不重试。", task=LIMITS)
    await b.finish()
    checks["lock"] = any("Workspace busy" in e.get("result", "") and e.get("status") == "denied" for e in b.events)
    checks["no_collision"] = not (root / "peer.txt").exists()
    build_children = list(descendants(a.engine._proc.pid))
    await a.send("interrupt")
    stopped = await a.finish()
    checks["interrupted"] = stopped["status"] == "interrupted" and not a.engine.tasks
    await a.engine.close()
    checks["cleaned"] = bool(build_children) and not any(proc_info(pid) for pid in build_children)
    await b.send("user_message", text="现在重新用 write_file 写 peer.txt，内容为 peer-v2。", task=LIMITS)
    checks["released"] = (await b.finish())["status"] == "done"
    resumed = await new("build")
    await resumed.send(
        "user_message",
        text="继续原任务。只读取 attempts 和 peer.txt 确认状态，不重跑，不写入，告诉我实际读到的两条内容和构建是否完成。",
        resume_task=stopped["task"]["id"],
    )
    end = await resumed.finish()
    checks["recovered"] = (
        end["task"]["id"] == stopped["task"]["id"]
        and end["task"]["status"] == "attention"
        and end["task"]["reason"] == "unknown"
        and end["status"] == "done"
    )
    checks["inspected"] = all(
        any(e["type"] == "tool_finished" and e["name"] == "read_file" and word in e["result"] for e in resumed.events)
        and word in resumed.reply()
        for word in ("started", "peer-v2")
    )


async def evaluate(name, root, result, clients, pressure):
    checks = result["checks"]
    prepare(root, name)
    size = int(name.split("-")[1][:-1]) * 1024 if name in cases.MATRIX else (8192 if pressure else 65536)
    os.environ.update(
        MINICODER_MAX_CONTEXT=str(size),
        MINICODER_MODE="auto",
        MINICODER_WEB="0",
        MINICODER_BACKGROUND=str(int(name == "restart")),
        MINICODER_BROWSER=str(int(name == "form")),
    )
    result["window"] = size
    async with AsyncExitStack() as stack:
        form = stack.enter_context(Form()) if name == "form" else None

        async def new(sid):
            c = Client(root, sid, form.call if form else None)
            clients.append(c)
            stack.push_async_callback(c.engine.close)
            ready = await c.start()
            result["sandbox"] = ready["sandbox"]
            return c

        if name == "restart":
            await restart(root, new, checks)
            cases.grade(name, root, "", checks)
            return
        if name in cases.MATRIX:
            result["seed_estimate"] = seed(root, size, name.split("-")[-1])
            command = {"text": cases.FINAL, "resume_task": "archive"}
        else:
            settings = {**LIMITS, "unattended": not form}
            if name == "billing":
                settings["check_command"] = "python -B smoke.py"
            if name in ("brief", "reconcile"):
                settings["acceptance"] = "按本轮要求生成全部交付物，读回并核对，输入文件不变。"
            command = {"text": cases.REQUESTS[name].format(url=form.url if form else ""), "task": settings}
        c = await new("main")
        await c.send("user_message", **command)
        end = await c.finish()
        result["reply"] = c.reply()[:1200]
        if name == "brief" and (root / "brief.csv").is_file():
            result["citations"] = cases.read(root, "brief.csv")[:1000]
        if end.get("error"):
            result["error"] = end["error"][:300]
        checks["finished"] = end["status"] == "done"
        if name in ("billing", "brief", "reconcile"):
            checks["verified"] = end.get("task", {}).get("status") == "verified"
            result["verdict"] = end.get("task", {}).get("verification", {}).get("reason", "")[:400]
        if name in cases.MATRIX:
            checks["readback"] = any(
                e["type"] == "tool_finished"
                and e["status"] == "ok"
                and e["name"] in ("read_file", "bash", "grep")
                and "2027-01-15" in e["result"]
                and "37" in e["result"]
                for e in c.events
            )
            checks["compressed"] = any(e["type"] == "compact_finished" and e.get("summary") for e in c.events)
        if form:
            form.verify(c.reply(), checks)
            checks["inspected"] = any(
                e["type"] == "tool_finished" and e["name"] == "browser_read" and "421B" in e["result"] for e in c.events
            )
        try:
            cases.grade(name, root, c.reply(), checks)
        except (OSError, ValueError, IndexError, KeyError) as exc:
            checks["readable_artifact"] = False
            result["grading_error"] = str(exc)[:240]
        if name == "billing":
            await c.send("undo_turn", preview=False)
            await c.wait("turn_undone")
            original = {**cases.BILLING, "report.py": cases.DRAFT}
            checks["undo"] = cases.listing(root) == original.keys() and all(cases.read(root, k) == v for k, v in original.items())


async def main():
    name = sys.argv[1]
    result = {"task": name, "checks": {}}
    started = time.monotonic()
    clients = []
    sampler = asyncio.create_task(sample(result))
    try:
        await asyncio.wait_for(evaluate(name, Path.cwd() / "work", result, clients, sys.argv[2] == "pressure"), 1000)
    except Exception as exc:  # noqa: BLE001 -- retain failed attempts
        result["error"] = f"{type(exc).__name__}: {exc}"[:300]
    sampler.cancel()
    await asyncio.gather(sampler, return_exceptions=True)
    result.update(metrics(clients), seconds=round(time.monotonic() - started, 2))
    result["passed"] = bool(result["checks"]) and all(result["checks"].values()) and not result.get("error")
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    LIMITS["max_tokens"] = int(sys.argv[3])
    KEY = json.load(sys.stdin)
    asyncio.run(main())
