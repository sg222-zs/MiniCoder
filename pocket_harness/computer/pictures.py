"""Looking at windows: what is the same for Linux and Windows. When has one stopped changing, what is new in it, and how to show that to the model.

x11.py and win32.py bring the pixels, see Sight.
"""

import struct
import time
import zlib
from collections import Counter
from typing import NamedTuple

from . import ComputerError


class Window(NamedTuple):
    id: int
    app: str  # the class the program gives its windows: Gnome-calculator, Google-chrome
    title: str
    pid: int
    box: tuple[int, int, int, int]  # x, y, width, height on the screen
    hidden: bool  # minimized, or on another workspace


class Sight:
    """The part of a Desktop that looks. The rest of it has active(), activate(), and _raw(window): [(its box on the screen, four bytes for
    each pixel: blue, green, red, nothing)] of the window and its open menus, also if other windows cover it."""

    def __init__(self):
        self.changed = False  # was anything to be seen of the last action?
        self.still = 0.2  # seconds without a change, then an action is over
        self.takeover = False  # is this action done with the user's own pointer and keyboard?
        self.clicked: tuple[int, int] | None = None  # the last place, on the screen

    def of(self, window: Window, entry: dict) -> bool:
        """Is it a window of this program of the menu?"""
        return window.app.lower() == entry["app"].lower()

    def picture(self, window: Window) -> tuple[bytearray, tuple[int, int, int, int]]:
        """(red, green and blue of the window with its open menus, the box of that on the screen)"""
        parts = self._raw(window)
        left, top = min(b[0] for b, _ in parts), min(b[1] for b, _ in parts)
        width, height = max(b[0] + b[2] for b, _ in parts) - left, max(b[1] + b[3] for b, _ in parts) - top
        canvas = bytearray(width * height * 3)
        for (x, y, wide, high), raw in parts:
            rgb = canvas if len(parts) == 1 else bytearray(wide * high * 3)
            rgb[0::3], rgb[1::3], rgb[2::3] = raw[2::4], raw[1::4], raw[0::4]
            if rgb is not canvas:
                for row in range(high):
                    start = ((y - top + row) * width + x - left) * 3
                    canvas[start:start + wide * 3] = rgb[row * wide * 3:(row + 1) * wide * 3]
        return canvas, (left, top, width, height)

    def settled(self, window: Window, least: float = 0.4, still: float = 0.2, most: float = 1.5, after_change: bool = False, active: int = 0,
                first=None) -> bool:
        """Wait until the window has changed and stopped changing. If nothing changes at all, `least` seconds are enough: Chrome takes 0.18
        until a click shows. after_change: then it has not worked, wait on. False if the time was up.
        active: the window that has to stay the active one, should a dialog come up and take the keyboard. first: how it looked before."""
        last = self._look(window)
        began = calm = time.monotonic()
        changed = self.changed = first is not None and differ(first, last)
        first = first or last
        while (now := time.monotonic()) - began < most:
            time.sleep(0.03 if most < 2 else 0.2)
            if active and self.active() != active:
                self.activate(active)
            seen = self._look(window)
            if seen is None:
                return True  # it has closed
            if differ(last, seen):
                calm = time.monotonic()
                changed = self.changed = changed or differ(first, seen)
            last = seen
            if (changed or (not after_change and now - began >= least)) and time.monotonic() - calm >= still:
                return True
        return False

    def _look(self, window: Window):
        try:
            return self._raw(window)
        except ComputerError:
            return None

    def loaded(self, window: Window, most: float, active: int) -> None:
        """Wait until a program that has just started shows more than an empty window or a logo."""
        end = time.monotonic() + most
        while self.settled(window, least=0.5, still=0.4, most=max(0.5, end - time.monotonic()), active=active) and time.monotonic() < end:
            seen = self._look(window)
            if seen is None or not nearly_empty(seen):
                return


def differ(a, b) -> bool:
    """Are two looks at a window different? A cursor that blinks does not count."""
    if a is None or b is None or [box for box, _ in a] != [box for box, _ in b]:
        return a is not b
    for ((_, _, width, _), before), (_, after) in zip(a, b):
        if before == after:
            continue
        size = width * 4
        rows = [i for i in range(0, len(before), size) if before[i:i + size] != after[i:i + size]]
        if len(rows) > 60:
            return True
        places = [n for i in rows for n in range(size) if before[i + n] != after[i + n]]
        if max(places) - min(places) > 4 * 4:
            return True
    return False


def nearly_empty(look) -> bool:
    (_, _, width, height), raw = look[0]
    rows = Counter(raw[i:i + width * 4] for i in range(0, len(raw), width * 4))
    return height - rows.most_common(1)[0][1] < 0.12 * height


def around(x: int, y: int, width: int, height: int) -> tuple[int, int, int, int]:
    """(left, top, width, height) of the surroundings of a place in a picture"""
    wide, high = min(width, 320), min(height, 200)
    return min(max(x - wide // 2, 0), width - wide), min(max(y - high // 2, 0), height - high), wide, high


def cut(rgb: bytes, width: int, box: tuple[int, int, int, int]) -> bytes:
    """Only this part of a picture"""
    left, top, wide, high = box
    return b"".join(bytes(rgb[(row * width + left) * 3:(row * width + left + wide) * 3]) for row in range(top, top + high))


def enlarged(rgb: bytes, width: int, box: tuple[int, int, int, int]) -> bytes:
    """A PNG of a part of a picture: twice as large, or as it is if it is large already. The models get large pictures made smaller, so
    that shows more too."""
    left, top, wide, high = box
    twice, rows = wide <= 640 and high <= 480, []
    for row in range(top, top + high):
        part = bytes(rgb[(row * width + left) * 3:(row * width + left + wide) * 3])
        if twice:
            large = bytearray(wide * 6)
            for color in range(3):
                large[color::6] = large[color + 3::6] = part[color::3]
            part = bytes(large) * 2
        rows.append(part)
    return png(b"".join(rows), wide * (1 + twice), high * (1 + twice))


def news(before: bytes, now: bytes, width: int, height: int) -> tuple[int, int, int, int] | None:
    """The box of the largest thing that has changed, like a menu that has opened. None if it is small, or nearly everything."""
    size, line, changed = 32, width * 3, Counter()
    for y in range(height):
        old, new = before[y * line:(y + 1) * line], now[y * line:(y + 1) * line]
        if old != new:
            changed.update((x // size, y // size) for x in range(0, width, size) if old[x * 3:(x + size) * 3] != new[x * 3:(x + size) * 3])
    left, largest = set(changed), []
    while left:  # what lies together is one thing
        group = [left.pop()]
        for x, y in group:
            near = {(x + i, y + j) for i in range(-2, 3) for j in range(-2, 3)} & left
            left -= near
            group += near
        largest = max(largest, group, key=len)
    if len(largest) < 6:  # a cursor, a button that lights up
        return None
    xs, ys = [x for x, _ in largest], [y for _, y in largest]
    x, y = min(xs) * size, min(ys) * size
    wide, high = min((max(xs) + 1) * size, width) - x, min((max(ys) + 1) * size, height) - y
    if wide * high >= 0.45 * width * height:
        return None
    # a button that has a new name says nothing without what is around it
    left, top = max(0, x - max(0, 240 - wide) // 2), max(0, y - max(0, 120 - high) // 2)
    wide, high = min(max(wide, 240), width), min(max(high, 120), height)
    return min(left, width - wide), min(top, height - high), wide, high


def replaced(before: bytes, now: bytes, width: int, height: int, x: int, y: int) -> bool:
    """Is something else at this place now? A cursor that blinks there is not enough."""
    differ = seen = 0
    for row in range(max(y - 24, 0), min(y + 25, height)):
        for at in range((row * width + max(x - 24, 0)) * 3, (row * width + min(x + 25, width)) * 3, 3):
            seen += 1
            differ += any(abs(before[at + i] - now[at + i]) > 12 for i in range(3))
    return differ > 0.06 * seen


def ring(rgb: bytearray, width: int, height: int, x: int, y: int) -> None:
    """Show where a click went."""
    for dy in range(-9, 10):
        for dx in range(-9, 10):
            if 49 <= dx * dx + dy * dy <= 81 and 0 <= x + dx < width and 0 <= y + dy < height:
                at = ((y + dy) * width + x + dx) * 3
                rgb[at:at + 3] = b"\xff\x00\xff"


def png(rgb: bytes, width: int, height: int) -> bytes:
    def part(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    rows = b"".join(b"\0" + rgb[i:i + width * 3] for i in range(0, len(rgb), width * 3))
    return b"\x89PNG\r\n\x1a\n" + part(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)) + part(b"IDAT", zlib.compress(rows, 6)) + part(b"IEND", b"")
