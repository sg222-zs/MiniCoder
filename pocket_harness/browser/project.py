"""The files of the project as pages: http://project-files.localhost/docs/index.html.

Nothing listens there. Chrome asks before each request to this address, and the answer
comes from here (Tab._on_Fetch_requestPaused), so there is no port that another program
or website could ask, and file:// with the whole disk behind it stays closed.

A page can read what is served from its own address, and send it elsewhere. So it gets
no more than a search of the model does: nothing outside the project, no .env, nothing
that the user's rules protect. Hidden files are left out as well, they often hold a token.
"""

import mimetypes
import os
import re
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

from ..permissions import DEFAULT_STORE, Permission

HOST = "project-files.localhost"
ORIGIN = f"http://{HOST}/"
PAGES = {".html", ".htm", ".xhtml", ".pdf"}  # what Chrome shows as it is meant to look
MAX_BODY = 70_000_000  # Chrome takes no message of more than 100 MB, and this one is in base64
MAX_PART = 4_000_000  # of a video, which is asked for in parts
_TYPES = mimetypes.MimeTypes()  # not guess_type(): on Windows that asks the registry, where .js may be plain text
for _type, _suffix in (("text/javascript", ".mjs"), ("font/woff2", ".woff2"), ("font/woff", ".woff"), ("application/wasm", ".wasm"), ("image/avif", ".avif")):
    _TYPES.add_type(_type, _suffix)


def address(name: str) -> str:
    """Of a file, by its path in the project."""
    return ORIGIN + quote(name)


def too_large(root: str | None, url: str) -> Path | None:
    """A PDF that has to be opened by Chrome itself, as it cannot be handed over. No other kind: a page that comes
    from a file could read what is beside it, a PDF cannot."""
    try:
        file = _find(root, unquote(urlsplit(url).path)) if root else None
        return file if file is not None and file.suffix.lower() == ".pdf" and file.stat().st_size > MAX_BODY else None
    except (OSError, ValueError):
        return None


def answer(root: str | None, url: str, part: str | None = None) -> tuple[int, dict[str, str], bytes]:
    """(status, headers, content). part: the Range header, if there is one."""
    try:
        file = _find(root, unquote(urlsplit(url).path)) if root else None
        if file is None:
            return _no(404, "There is no such file in this project.")
        size = file.stat().st_size
        kind = _TYPES.guess_type(file.name)[0] or "application/octet-stream"
        if kind.startswith("text/") and kind != "text/html":  # HTML can say it by itself
            kind += "; charset=utf-8"
        headers = {"Content-Type": kind, "Cache-Control": "no-store", "Accept-Ranges": "bytes"}
        with file.open("rb") as f:
            if wanted := re.fullmatch(r"bytes=(\d+)-(\d*)", part or ""):
                first, last = int(wanted[1]), min(int(wanted[2] or size), size - 1)
                if first > last:
                    return 416, {"Content-Range": f"bytes */{size}"}, b""
                f.seek(first)
                data = f.read(min(last - first + 1, MAX_PART))
                return 206, {**headers, "Content-Range": f"bytes {first}-{first + len(data) - 1}/{size}"}, data
            if size > MAX_BODY:
                return _no(413, "This file is too large to be shown here.")
            return 200, headers, f.read()
    except (OSError, ValueError):
        return _no(404, "This file cannot be read.")


def _find(root: str, path: str) -> Path | None:
    base = Path(os.path.realpath(root))
    wanted = path.strip("/")
    if any(part.startswith(".") for part in wanted.split("/")):
        return None
    real = Path(os.path.realpath(base / wanted))
    if real.is_dir():
        real = Path(os.path.realpath(real / "index.html"))
    if not real.is_relative_to(base) or not real.is_file() or any(p.startswith(".") for p in real.relative_to(base).parts):
        return None
    permission = Permission(persist_path=DEFAULT_STORE, workspace=base)
    return real if not permission.problem and permission.searchable(base)(real) else None


def _no(status: int, text: str) -> tuple[int, dict[str, str], bytes]:
    return status, {"Content-Type": "text/plain; charset=utf-8", "Cache-Control": "no-store"}, text.encode()
