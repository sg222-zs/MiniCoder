"""minicoder-host: the protocol of sessions.py on stdin and stdout, as JSON lines.

For a window that starts us as a child process. Compared with the web server
there is no port, so no other program and no website can reach us, and there
is no token to keep.

The end of stdin means that the window is gone, however it ended: the system
closes the pipe even if it was killed. All conversations are then stopped and
saved, and we exit. The engines do the same if we are killed.
"""

import argparse
import asyncio
import contextlib
import json
import os
import signal
import subprocess
import sys
import threading
import uuid

from ..serve import claim_stdio
from .sessions import Client, Host


async def serve(reader, writer, host: Host | None = None) -> None:
    host = host or Host()
    loop = asyncio.get_running_loop()
    lines: asyncio.Queue[bytes | None] = asyncio.Queue()  # None: the end
    for signum in (signal.SIGTERM, signal.SIGINT):
        with contextlib.suppress(NotImplementedError):  # Windows
            loop.add_signal_handler(signum, lines.put_nowait, None)

    def read() -> None:
        with contextlib.suppress(OSError, ValueError, RuntimeError):  # RuntimeError: we have ended first
            for line in reader:
                loop.call_soon_threadsafe(lines.put_nowait, line)
        with contextlib.suppress(RuntimeError):
            loop.call_soon_threadsafe(lines.put_nowait, None)

    def write(message: dict) -> None:
        writer.write(json.dumps(message, ensure_ascii=False).encode("utf-8", "replace") + b"\n")
        writer.flush()

    async def send(message: dict) -> None:
        try:
            await asyncio.to_thread(write, message)  # a full pipe must not stop the conversations
        except (OSError, ValueError):
            lines.put_nowait(None)

    threading.Thread(target=read, name="stdin", daemon=True).start()
    client = Client(host, send, local=True)
    updates = asyncio.create_task(client.run())
    try:
        while (line := await lines.get()) is not None:
            if line.strip():
                try:
                    command = json.loads(line)
                except ValueError:
                    command = None
                await client.receive(command)
    finally:
        updates.cancel()
        client.leave()
        await host.close()


def login_path() -> str | None:
    """PATH as it is in the user's terminal. A program that was started from an
    icon has a short one, without the python, node or git that the agent's
    commands should find: those are added in files that only a shell reads."""
    if os.name == "nt":
        return None  # there it is the same for all
    mark = uuid.uuid4().hex  # such files may also print a greeting
    try:
        done = subprocess.run(
            [os.environ.get("SHELL") or "/bin/sh", "-ilc", f"echo {mark}; /usr/bin/env; echo {mark}"],
            stdin=subprocess.DEVNULL, capture_output=True, timeout=10, check=False, start_new_session=True)
    except (OSError, subprocess.TimeoutExpired):
        return None
    parts = os.fsdecode(done.stdout).split(mark)
    found = [line[5:] for line in parts[1].splitlines() if line.startswith("PATH=")] if len(parts) == 3 else []
    return found[0] if found else None


def main() -> None:
    parser = argparse.ArgumentParser(prog="minicoder-host", description="Conversations for a desktop window: "
                                     "reads requests from stdin and writes events to stdout, as JSON lines.")
    parser.add_argument("--login-path", action="store_true", help="Take PATH from the login shell: for a start from an icon")
    args = parser.parse_args()
    stdio = claim_stdio()
    if args.login_path and (path := login_path()):
        os.environ["PATH"] = path
    asyncio.run(serve(*stdio))


if __name__ == "__main__":
    sys.exit(main())
