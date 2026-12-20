"""Runs inside a Terminal-Bench container: one task as one turn, then what it cost, as JSON.

    python inside.py TASK.md RESULT.json SECONDS

The bundled Python of the desktop app runs it (desktop/runtime), with this source
next to it, so nothing is installed in the task's image. The container is the
sandbox, so the agent runs in full mode, like other harnesses do there.
"""
import collections
import json
import os
import signal
import ssl
import sys
import time
import uuid
from pathlib import Path


def trust(bundle: str) -> None:
    """Many task images have no CA certificates. The model client of this process alone
    trusts the bundle that came along: an environment variable would reach the task's commands."""
    if not os.path.exists(bundle):
        return
    import httpcore2

    httpcore2.default_ssl_context = lambda **_: ssl.create_default_context(cafile=bundle)
    for module in ("httpcore2._ssl", "httpx2._config"):
        if hasattr(sys.modules.get(module), "default_ssl_context"):
            sys.modules[module].default_ssl_context = httpcore2.default_ssl_context


def main() -> None:
    task, out, seconds = sys.argv[1], sys.argv[2], int(sys.argv[3])
    trust(os.path.join(os.path.dirname(os.path.abspath(__file__)), "cacert.pem"))
    from minicoder import start
    from minicoder.config import API_KEYS, Config

    config = Config.from_env()
    for key in API_KEYS:  # the agent's commands need no copy of it
        os.environ.pop(key, None)
    config.mode, config.sandbox, config.autosave = "full", "off", False
    agent, _, _ = start.build(config, "tb2-" + uuid.uuid4().hex[:8])
    calls = collections.Counter()
    announce = agent._announce
    agent._announce = lambda tc, on_tool: (calls.update([tc.name]), announce(tc, on_tool))[1]

    def stop(*_):
        raise TimeoutError(f"stopped after {seconds} s")

    signal.signal(signal.SIGALRM, stop)
    signal.alarm(seconds)
    began, answer, error = time.monotonic(), "", None
    try:
        answer = agent.chat(Path(task).read_text(encoding="utf-8"))
    except BaseException as e:  # noqa: BLE001 -- the result is written in any case
        error = f"{type(e).__name__}: {e}"
    finally:
        signal.alarm(0)
        usage = agent._usage()
        with open(out, "w", encoding="utf-8") as f:
            json.dump({"answer": (answer or "")[-3000:], "error": error, "ended": agent.ended,
                       "seconds": round(time.monotonic() - began, 1), "tools": dict(calls), **usage}, f)


if __name__ == "__main__":
    main()
