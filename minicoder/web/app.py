"""The web server behind the page: static files, a few JSON requests, one WebSocket.

Who may connect matters here, because this server runs commands. It listens
on 127.0.0.1 only, but that is not enough: any website open in the user's
browser can send requests to 127.0.0.1 too. So
- requests must name us in `Host` (a DNS rebinding attack cannot),
- a WebSocket must come from our own page (`Origin`, set by the browser),
- and both need the token printed at start-up, which no other site knows.
The token travels in the URL's fragment, which browsers do not send, then in a
header or the first message: never in a URL, where logs would keep it.
"""

import argparse
import asyncio
import contextlib
import hmac
import json
import secrets
import socket
import sys
import webbrowser
from pathlib import Path

from .. import checkpoints
from ..llm import PRICING_FILE
from ..tools.edit import unified_diff
from . import projects
from .engine import Engine, coalesce

STATIC = Path(__file__).parent / "static"
FORWARDED = {"user_message", "approval_response", "interrupt", "set_plan_mode", "set_mode", "set_model", "undo"}
HELLO_TIMEOUT = 5  # seconds an unidentified connection may stay open
MAX_FILE = 256 * 1024  # larger files are listed without a diff


def create_app(token: str, port: int, engine: Engine | None = None):
    from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
    from fastapi.responses import FileResponse, PlainTextResponse
    from fastapi.staticfiles import StaticFiles

    engine = engine or Engine()
    hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
    headers = {
        # the page loads nothing from elsewhere. An image in a reply would be
        # a way out for data: its address is fetched without anybody clicking
        "Content-Security-Policy": (
            "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
            f"connect-src 'self' {' '.join(f'ws://{h}' for h in sorted(hosts))}; "
            "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
        ),
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
        "Cache-Control": "no-cache",  # a new version must not run on old scripts
    }

    @contextlib.asynccontextmanager
    async def lifespan(_app):
        yield
        await engine.close()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    def known(candidate) -> bool:
        return isinstance(candidate, str) and hmac.compare_digest(candidate.encode(), token.encode())

    @app.middleware("http")
    async def guard(request: Request, call_next):
        if request.headers.get("host") not in hosts:
            return PlainTextResponse("wrong host", status_code=403)
        if request.url.path.startswith("/api/") and not known(
            request.headers.get("authorization", "").removeprefix("Bearer ")
        ):
            return PlainTextResponse("missing or wrong token", status_code=401)
        response = await call_next(request)
        response.headers.update(headers)
        return response

    @app.get("/")
    async def page():
        return FileResponse(STATIC / "index.html")

    @app.get("/api/projects")
    def list_projects():  # not async: it reads files, so FastAPI runs it on a thread
        return projects.list_projects(engine.cwd)

    @app.delete("/api/projects")
    def remove_project(path: str):
        projects.remove(path)

    @app.get("/api/folders")
    def folders(path: str = "~"):
        try:
            return projects.list_folders(path)
        except ValueError as e:
            raise HTTPException(404, str(e)) from e

    @app.get("/api/changes")
    def changes(session_id: str):
        if session_id != engine.session_id:
            raise HTTPException(404)
        return session_changes(session_id)

    @app.websocket("/ws")
    async def websocket(ws: WebSocket):
        if ws.headers.get("host") not in hosts or ws.headers.get("origin") not in {f"http://{h}" for h in hosts}:
            await ws.close(4403)  # before accept(): the handshake fails with 403
            return
        await ws.accept()
        try:
            hello = await asyncio.wait_for(ws.receive_json(), HELLO_TIMEOUT)
        except (asyncio.TimeoutError, ValueError, KeyError, WebSocketDisconnect):
            hello = None
        if not isinstance(hello, dict) or not known(hello.get("token")):
            with contextlib.suppress(RuntimeError):  # it may have left already
                await ws.close(4401)
            return
        try:
            await engine.ensure_started()
        except (OSError, ValueError) as e:
            await ws.send_json({"type": "problem", "message": f"cannot start the engine: {e}"})

        async def send_events():
            with contextlib.suppress(WebSocketDisconnect, RuntimeError):  # the page left
                await _send_events(ws, engine, hello)

        sender = asyncio.create_task(send_events())
        try:
            while True:
                await _receive(ws, engine)
        except WebSocketDisconnect:
            pass
        finally:
            sender.cancel()

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app


async def _send_events(ws, engine: Engine, hello: dict) -> None:
    """Keep one page up to date, from wherever it stopped reading.

    A slow page does not slow anybody else down: what happens while it is
    busy waits in the log, and reaches it as one larger batch.
    """
    stream, after = hello.get("stream"), hello.get("after")
    if not isinstance(after, int) or not 0 <= after <= len(engine.log):
        stream = None
    await ws.send_json({"type": "connected"})  # also when the page has missed nothing
    while True:
        bell = engine.bell  # taken before looking, or a change in between would be missed
        if stream != engine.stream:
            stream, after = engine.stream, 0
            await ws.send_json({
                "type": "reset", "stream": stream, "session_id": engine.session_id,
                "cwd": engine.cwd, "models": _priced_models(),
            })
        elif after < len(engine.log):
            events = engine.log[after:]
            after = len(engine.log)
            await ws.send_json({"type": "events", "events": coalesce(events)})
        else:
            await bell.wait()


async def _receive(ws, engine: Engine) -> None:
    try:
        command = await ws.receive_json()
    except (ValueError, KeyError):
        command = None
    kind = command.get("type") if isinstance(command, dict) else None
    problem = None
    if kind == "open_session":
        session_id, project = command.get("session_id"), command.get("project")
        try:
            if any(value is not None and not isinstance(value, str) for value in (session_id, project)):
                raise ValueError("session_id and project must be strings")
            await engine.open(session_id, project)
        except (OSError, ValueError) as e:
            problem = f"cannot open this session: {e}"
    elif kind in FORWARDED:
        if not await engine.send(command):
            problem = "the engine is not running"
    else:
        problem = f"unknown command {kind!r}"
    if problem:
        await ws.send_json({"type": "problem", "message": problem})


def _priced_models() -> list[str]:
    """Suggestions for the model field: what the user keeps prices for."""
    try:
        return sorted(json.loads(PRICING_FILE.read_text(encoding="utf-8")))
    except (OSError, ValueError, TypeError):
        return []


def session_changes(session_id: str) -> list[dict]:
    """Each file the session changed: how it was before, against how it is now.
    Files changed through bash are missing, as they are for undo."""
    changes = []
    for path, before in checkpoints.changed_files(session_id).items():
        try:
            file = Path(path)
            after = file.read_bytes() if file.exists() else None
        except OSError:
            continue
        if before == after:
            continue
        status = "added" if before is None else "deleted" if after is None else "modified"
        change = {"path": path, "status": status, "diff": None}
        if max(len(before or b""), len(after or b"")) <= MAX_FILE:
            with contextlib.suppress(UnicodeDecodeError):
                change["diff"] = unified_diff((before or b"").decode(), (after or b"").decode(), path)
        changes.append(change)
    return changes


def main() -> None:
    parser = argparse.ArgumentParser(prog="minicoder-web", description="Local web page for minicoder. Starts in this directory; others can be opened on the page.")
    parser.add_argument("--port", type=int, default=8765, help="Port on 127.0.0.1 (default: 8765; 0 picks a free one)")
    parser.add_argument("--no-open", action="store_true", help="Only print the address, do not open a browser")
    args = parser.parse_args()
    try:
        import fastapi  # noqa: F401
        import uvicorn
    except ImportError:
        sys.exit('minicoder-web needs extra packages: pip install -e ".[web]"')

    # bound here, not by uvicorn: the address is then ready before the browser asks for it
    listener = socket.socket()
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        listener.bind(("127.0.0.1", args.port))
        listener.listen()
    except (OSError, OverflowError) as e:
        sys.exit(f"Cannot listen on 127.0.0.1:{args.port}: {e}. Try another --port.")
    port = listener.getsockname()[1]
    token = secrets.token_urlsafe(32)
    url = f"http://127.0.0.1:{port}/#token={token}"
    print(f"MiniCoder in {Path.cwd()}\n  {url}\nCtrl+C stops it. The address contains your access token: do not share it.", flush=True)
    if not args.no_open:
        webbrowser.open(url)
    config = uvicorn.Config(create_app(token, port), log_level="warning", timeout_graceful_shutdown=2)
    with contextlib.suppress(KeyboardInterrupt):
        uvicorn.Server(config).run(sockets=[listener])


if __name__ == "__main__":
    main()
