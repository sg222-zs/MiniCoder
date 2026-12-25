"""Can a model see pictures? The only way to know is to show it one.

Some services do not report an error when a model cannot: deepseek-v4-pro drops
the picture and answers as if there had been none. So before the first picture,
each model is asked to read a number from one. The answer is remembered.

And some that can lose those in the results of tools: chat completions have only text there, so a relay of
OpenAI's models drops them (2026-12-24). That is asked as well, and then they follow in a message of the user.

A relay of DeepSeek shows only the latest 8 of a request, and says nothing about the others either. A limit for all
because of that made another model open the same 12 pictures 80 times. So before a request has more than MANY of them, the model is
shown AT_ONCE and asked what it sees.
"""

import base64
import random
import re
import struct
import time
import zlib
from pathlib import Path

from .limits import read_json, write_json

VISION_FILE = Path.home() / ".minicoder" / "vision.json"
ASK_AGAIN = 7 * 86400  # seconds. A service may give a model eyes later; it will not take them away

MANY, AT_ONCE = 8, 24  # so many are sent without a question; and with this one we ask, so more than this is never sent

# 3 x 5 pixels for each digit, row by row
_DIGITS = ("111101101101111", "010110010010111", "111001111100111", "111001111001111", "101101111001001",
           "111100111001111", "111100111101111", "111001001001001", "111101111101111", "111101111001111")
_SCALE, _MARGIN = 16, 24


def question(tool: bool = False) -> tuple[list[dict], str]:
    """A message with a picture of a number, and the number. tool: in the result of a tool."""
    number = str(random.randint(1000, 9999))
    url = "data:image/png;base64," + base64.b64encode(number_png(number)).decode()
    asked = "Which number does the picture show? Reply with its digits only, or with 'none' if there is no picture."
    picture = {"type": "image_url", "image_url": {"url": url}}
    if tool:
        call = {"id": "call_1", "type": "function", "function": {"name": "show_picture", "arguments": "{}"}}
        return [{"role": "user", "content": f"Call show_picture once. {asked}"}, {"role": "assistant", "content": None, "reasoning_content": "", "tool_calls": [call]},
                {"role": "tool", "tool_call_id": "call_1", "content": [{"type": "text", "text": "The picture:"}, picture]}], number
    return [{"role": "user", "content": [{"type": "text", "text": asked}, picture]}], number


def many() -> tuple[list[dict], list[str]]:
    """A message with AT_ONCE pictures, and the numbers on them."""
    numbers = [str(n) for n in random.sample(range(10, 100), AT_ONCE)]
    asked = "Each picture shows a number of two digits. List the numbers of all the pictures you see, in their order, with spaces between them, and nothing else."
    return [{"role": "user", "content": [{"type": "text", "text": asked}, *(
        {"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(number_png(n)).decode()}} for n in numbers)]}], numbers


def seen_of(numbers: list[str], reply: str) -> int | None:
    """How many of the latest ones the model has named. None: something else, so nobody knows."""
    said = re.findall(r"\d+", reply)
    return len(said) if said and said == numbers[-len(said):] else None


TOOL = {"type": "function", "function": {"name": "show_picture", "description": "Shows a picture", "parameters": {"type": "object", "properties": {}}}}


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


def recall(model: str, tool: bool = False) -> bool | None:
    """What we know about this model; None means nothing, or nothing recent."""
    entry = read_json(VISION_FILE).get(model)
    if tool:
        return entry["in_tools"] if isinstance(entry, dict) and isinstance(entry.get("in_tools"), bool) else None
    if not isinstance(entry, dict) or not isinstance(entry.get("sees"), bool):
        return None
    checked = entry.get("checked")
    fresh = isinstance(checked, (int, float)) and time.time() - checked < ASK_AGAIN
    return entry["sees"] if entry["sees"] or fresh else None


def remember(model: str, sees: bool, tool: bool = False) -> None:
    known = read_json(VISION_FILE)
    entry = known.get(model) if isinstance(known.get(model), dict) else {}
    write_json(VISION_FILE, {**known, model: {**entry, **({"in_tools": sees} if tool else {"sees": sees, "checked": int(time.time())})}})


def at_once(model: str) -> int | None:
    """How many pictures of one request this model gets to see. None: not asked yet, or long ago and it was not all of them."""
    entry = read_json(VISION_FILE).get(model)
    known = entry.get("at_once") if isinstance(entry, dict) else None
    if not isinstance(known, dict) or not isinstance(known.get("shown"), int) or not isinstance(known.get("checked"), (int, float)):
        return None
    return known["shown"] if known["shown"] >= AT_ONCE or time.time() - known["checked"] < ASK_AGAIN else None


def remember_at_once(model: str, shown: int) -> None:
    known = read_json(VISION_FILE)
    entry = known.get(model) if isinstance(known.get(model), dict) else {}
    write_json(VISION_FILE, {**known, model: {**entry, "at_once": {"shown": shown, "checked": int(time.time())}}})
