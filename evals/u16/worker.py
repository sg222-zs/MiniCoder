"""One case in a fresh HOME, through the desktop Host Engine, like evals/u12/worker.py."""
import asyncio
import json
import os
import sys
import time
from contextlib import AsyncExitStack
from pathlib import Path

from evals.u12 import worker as u12

from .cases import CASES
from .prepare import grade, prepare

LIMITS = {"timeout_s": 900, "max_tokens": 600_000, "unattended": True}


def environment(root: Path) -> None:
    bindir = Path.home() / "bin"  # the sandbox hides /home, including the developer's virtual environment
    bindir.mkdir()
    (bindir / "python").symlink_to("/usr/bin/python3")
    os.environ["PATH"] = f"{bindir}:/usr/bin:/bin"
    config = Path.home() / ".minicoder"
    config.mkdir(exist_ok=True)
    (config / "permissions.json").write_text(json.dumps({"deny": ["read_file:/home/**", "read_file:/root/**",
                                                                  "web_search", "preview_server"]}))
    os.environ.update(MINICODER_MODE="auto", MINICODER_WEB="0", MINICODER_BACKGROUND="1")
    root.mkdir()


def trace(clients):
    """What happened, step by step: enough to see where tokens went, without the full texts."""
    steps = []
    for e in (e for c in clients for e in c.events):
        if e["type"] == "tool_started":
            steps.append({"tool": e["name"], "args": json.dumps(e.get("arguments"), ensure_ascii=False)[:300]})
        elif e["type"] == "tool_finished" and steps and "status" not in steps[-1]:
            steps[-1].update(status=e["status"], result_chars=len(str(e.get("result", ""))),
                             result_head=str(e.get("result", ""))[:160])
        elif e["type"] == "usage":
            steps.append({"request": e.get("context_tokens"), "prompt": e.get("prompt_tokens"),
                          "cached": e.get("cached_tokens")})
        elif e["type"] == "compact_finished":
            steps.append({"compact": e.get("status"), "before": e.get("before"), "after": e.get("after")})
    return steps


async def session(name, root, result, clients):
    async with AsyncExitStack() as stack:
        c = u12.Client(root, "main")
        clients.append(c)
        stack.push_async_callback(c.engine.close)
        ready = await c.start()
        result["sandbox"] = ready["sandbox"]
        result["turns"] = []
        for text in (CASES[name].REQUEST, *getattr(CASES[name], "FOLLOWUPS", ())):
            await c.send("user_message", text=text, task=LIMITS)  # follow-ups: one session, as a user would go on
            end = await c.finish()
            result["turns"].append({"status": end["status"], "task_status": end.get("task", {}).get("status")})
        result["reply"] = c.reply()[-800:]
        result["status"] = end["status"]
        result["task_status"] = end.get("task", {}).get("status")
        result["reason"] = end.get("task", {}).get("reason")
        if end.get("error"):
            result["error"] = end["error"][:300]


async def main():
    name = sys.argv[1]
    result = {"task": name, "kind": CASES[name].KIND, "checks": {}}
    root = Path.cwd() / "work"
    environment(root)
    original = prepare(name, root)
    result["window"] = int(os.environ.get("MINICODER_MAX_CONTEXT") or 0) or None
    started = time.monotonic()
    clients = []
    try:
        await asyncio.wait_for(session(name, root, result, clients), LIMITS["timeout_s"] + 120)
    except Exception as exc:  # noqa: BLE001 -- keep failed attempts
        result["error"] = f"{type(exc).__name__}: {exc}"[:300]
    result.update(u12.metrics(clients), seconds=round(time.monotonic() - started, 2))
    result["trace"] = trace(clients)
    # Out of time or budget may still have left correct work: the checks decide.
    result["checks"] = grade(name, root, original)
    result["passed"] = all(result["checks"].values())
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    LIMITS["max_tokens"] = int(sys.argv[2])
    u12.KEY = json.load(sys.stdin)
    asyncio.run(main())
