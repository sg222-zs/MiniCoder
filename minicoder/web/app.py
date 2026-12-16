"""The web server behind the page: static files, uploads, one WebSocket. The page
is built from ui/ in the repository. What the socket reaches is the Host in
../host/sessions.py, which explains the protocol.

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
import secrets
import socket
import sys
import webbrowser
from pathlib import Path
from urllib.parse import unquote

from .. import attachments
from ..host.sessions import Client, Host

STATIC = Path(__file__).parent / "static"
HELLO_TIMEOUT = 5  # seconds an unidentified connection may stay open


def create_app(token: str, port: int, host: Host | None = None):
    from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
    from fastapi.responses import FileResponse, PlainTextResponse
    from fastapi.staticfiles import StaticFiles

    host = host or Host(keep_keys=True)
    hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
    origins = {f"http://{h}" for h in hosts}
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
        await host.close()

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
        if not (STATIC / "index.html").is_file():  # a checkout: releases bring it along
            return PlainTextResponse("The page has not been built yet. In the folder ui/ run:\n\n  npm ci\n  npm run build\n", 503)
        return FileResponse(STATIC / "index.html")

    @app.post("/api/uploads")
    async def upload(request: Request, session_id: str):
        """The body is the file. Its name is in a header, since URLs end up in logs."""
        if request.headers.get("origin") not in origins:
            raise HTTPException(403)
        if session_id not in host.sessions:
            raise HTTPException(404)
        data = bytearray()
        async for chunk in request.stream():  # the length it announces may be wrong
            data += chunk
            if len(data) > attachments.MAX_DOCUMENT:
                raise HTTPException(413)
        name = unquote(request.headers.get("x-file-name", ""))
        try:
            return await host.upload(session_id, bytes(data), name)
        except attachments.TooLarge as e:
            raise HTTPException(413) from e
        except ValueError as e:
            raise HTTPException(415, str(e)) from e

    @app.get("/api/uploads/{id}")
    def uploaded_picture(id: str, session_id: str):
        try:
            path = host.picture(session_id, id)
        except ValueError as e:
            raise HTTPException(404) from e
        return FileResponse(path, media_type=attachments.MIME[path.suffix])

    @app.websocket("/ws")
    async def websocket(ws: WebSocket):
        if ws.headers.get("host") not in hosts or ws.headers.get("origin") not in origins:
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

        async def send(message: dict) -> None:
            with contextlib.suppress(WebSocketDisconnect, RuntimeError):  # the page left
                await ws.send_json(message)

        client = Client(host, send)
        updates = asyncio.create_task(client.run())
        try:
            while True:
                try:
                    command = await ws.receive_json()
                except (ValueError, KeyError):
                    command = None
                await client.receive(command)
        except WebSocketDisconnect:
            pass
        finally:
            updates.cancel()
            client.leave()

    app.mount("/assets", StaticFiles(directory=STATIC / "assets", check_dir=False), name="assets")
    return app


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
