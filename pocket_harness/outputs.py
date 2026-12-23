"""Results that are too long for the conversation.

Each request sends the whole conversation again, so a log of 100,000 lines would be paid
for many times, and push out everything else. The model gets its beginning and its end.
All of it goes to a file of this session, which the model can search with grep or read in
parts. So a test run of ten minutes does not have to be repeated to see its middle.
"""

import atexit
import itertools
import json
import re
import shutil
import tempfile
from pathlib import Path

from .context import _approx_tokens, shorten

MAX_TOKENS = 25_000  # of one result
_folder: Path | None = None
_numbers = itertools.count(1)


def folder() -> Path | None:
    """Where the files are, None before the first one. The model may read there, see start.py."""
    return _folder


def fit(text: str, limit: int | None = None) -> str:
    """The text, or its beginning and end if it is longer than `limit` characters. Without one: than MAX_TOKENS."""
    if limit is None:
        tokens = _approx_tokens(text) if len(text) > MAX_TOKENS else 0  # no text has more tokens than characters
        limit = len(text) if tokens <= MAX_TOKENS else len(text) * MAX_TOKENS // tokens
    if len(text) <= limit:
        return text
    try:
        path = _save(text)
    except OSError:
        return shorten(text, limit)
    return shorten(text, limit, f"All of it is in {path}: search it with grep, or read a part with read_file")


def tight(text: str) -> str:
    """JSON without its indentation, and with \\u4e2d as the character that it is: the same data, often in
    half of the tokens. Anything else stays as it is."""
    if text[:1] not in "[{" or not ("\n" in text or "\\u" in text or '": ' in text):
        return text
    try:
        json.loads(text)
    except (ValueError, RecursionError):
        return text
    return _JSON.sub(lambda m: _readable(m[1]) if m[1] else "", text)


_JSON = re.compile(r'("(?:[^"\\]|\\.)*")|\s+')


def _readable(string: str) -> str:
    """Only what cannot be mistaken: no quotes, backslashes, control characters or halves of a pair."""
    def one(m) -> str:
        char = chr(int(m[2], 16))
        return m[1] + char if len(m[1]) % 2 == 0 and char.isprintable() and char not in '"\\' and not "\ud800" <= char <= "\udfff" else m[0]
    return re.sub(r"(\\*)\\u([0-9a-fA-F]{4})", one, string) if "\\u" in string else string


def _save(text: str) -> Path:
    global _folder
    if _folder is None:
        _folder = Path(tempfile.mkdtemp(prefix="pocket-harness-out-")).resolve()  # only for this user
        atexit.register(shutil.rmtree, _folder, ignore_errors=True)
    path = _folder / f"result_{next(_numbers)}.txt"
    path.write_text(text, encoding="utf-8", errors="replace")
    return path
