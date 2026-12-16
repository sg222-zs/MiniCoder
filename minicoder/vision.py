"""Can a model see pictures? The only way to know is to show it one.

Some services do not report an error when a model cannot: deepseek-v4-pro drops
the picture and answers as if there had been none. So before the first picture,
each model is asked to read a number from one. The answer is remembered.
"""

import base64
import json
import os
import random
import struct
import time
import zlib
from pathlib import Path

VISION_FILE = Path.home() / ".minicoder" / "vision.json"
ASK_AGAIN = 7 * 86400  # seconds. A service may give a model eyes later; it will not take them away

# 3 x 5 pixels for each digit, row by row
_DIGITS = ("111101101101111", "010110010010111", "111001111100111", "111001111001111", "101101111001001",
           "111100111001111", "111100111101111", "111001001001001", "111101111101111", "111101111001111")
_SCALE, _MARGIN = 16, 24


def question() -> tuple[list[dict], str]:
    """A message with a picture of a number, and the number."""
    number = str(random.randint(1000, 9999))
    url = "data:image/png;base64," + base64.b64encode(number_png(number)).decode()
    return [{"role": "user", "content": [
        {"type": "text", "text": "Which number does the picture show? Reply with its digits only, "
                                 "or with 'none' if there is no picture."},
        {"type": "image_url", "image_url": {"url": url}},
    ]}], number


def number_png(number: str) -> bytes:
    """Black digits on white, as a grayscale PNG."""
    width = 4 * _SCALE * len(number) + 2 * _MARGIN
    blank = b"\0" + b"\xff" * width  # each row begins with its filter, 0
    rows = [blank] * _MARGIN
    for y in range(5):
        pixels = "".join(_DIGITS[int(digit)][3 * y:3 * y + 3] + "0" for digit in number)
        line = b"".join((b"\0" if pixel == "1" else b"\xff") * _SCALE for pixel in pixels)
        rows += [b"\0" + b"\xff" * _MARGIN + line + b"\xff" * _MARGIN] * _SCALE
    rows += [blank] * _MARGIN

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    header = struct.pack(">IIBBBBB", width, len(rows), 8, 0, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(b"".join(rows))) + chunk(b"IEND", b"")


def recall(model: str) -> bool | None:
    """What we know about this model; None means nothing, or nothing recent."""
    entry = _read().get(model)
    if not isinstance(entry, dict) or not isinstance(entry.get("sees"), bool):
        return None
    checked = entry.get("checked")
    fresh = isinstance(checked, (int, float)) and time.time() - checked < ASK_AGAIN
    return entry["sees"] if entry["sees"] or fresh else None


def remember(model: str, sees: bool) -> None:
    known = {**_read(), model: {"sees": sees, "checked": int(time.time())}}
    try:
        VISION_FILE.parent.mkdir(parents=True, exist_ok=True)
        temporary = VISION_FILE.with_suffix(f".{os.getpid()}.tmp")
        temporary.write_text(json.dumps(known, indent=2) + "\n", encoding="utf-8")
        os.replace(temporary, VISION_FILE)
    except OSError:
        pass  # asked again next time


def _read() -> dict:
    try:
        known = json.loads(VISION_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return known if isinstance(known, dict) else {}
