"""What is in a window, by name, on Windows: UI Automation, what screen readers use. The same methods as elements.py has for Linux.

Here nearly every program tells: also Chrome since version 138, Electron, WPF and the Store. It presses buttons and fills fields without
any pointer. It is COM: methods are called by their place in a table, the numbers below. They never change, and come from UIAutomationClient.h.

Never give an element the focus with it (SetFocus): that brings its window to the front, whatever the user is doing. A click does not.
"""

import ctypes as c
import struct
import time
from ctypes import wintypes as w

from .elements import MAX, MAX_ALL, tidy

PTR = c.c_void_p
NAMES = ("button", "calendar", "check box", "combo box", "edit", "link", "image", "list item", "list", "menu", "menu bar", "menu item", "progress bar", "radio button",
         "scroll bar", "slider", "spinner", "status bar", "tab list", "tab", "text", "tool bar", "tool tip", "tree", "tree item", "custom", "group", "thumb", "grid", "grid row",
         "document", "split button", "window", "pane", "header", "column header", "table", "title bar", "separator", "semantic zoom", "app bar")  # types, from 50000 on
LAYOUT = frozenset({"menu bar", "scroll bar", "tab list", "tool bar", "group", "thumb", "window", "pane", "title bar", "separator", "custom", "list", "document", "header", "table", "grid", "app bar"})
TEXTS = frozenset({"edit", "document", "text", "group"})
PRESSED = frozenset({"button", "check box", "radio button", "combo box", "list item", "tab", "menu item", "tree item", "split button", "link"})
NAME, KIND, PLACE, FOCUS, CAN_FOCUS, ENABLED, AWAY, PASSWORD, INVOKE, SCROLLS, VALUE, EXPANDED, SELECTED, TOGGLED = (
    30005, 30003, 30001, 30008, 30009, 30010, 30022, 30019, 30031, 30034, 30045, 30070, 30079, 30086)  # properties
LATER = 0x80131505  # it did not answer in time: a button that has opened a dialog, for one


class _Value(c.Structure):
    """VARIANT"""
    _fields_ = [("kind", w.WORD), ("more", w.WORD * 3), ("data", c.c_ulonglong), ("end", PTR)]


def _guid(text: str):
    a, b, d, e, f = text.split("-")
    return c.create_string_buffer(struct.pack("<IHH", int(a, 16), int(b, 16), int(d, 16)) + bytes.fromhex(e + f), 16)


def _call(thing, index: int, *arguments, types=()) -> int:
    table = c.cast(thing, c.POINTER(c.POINTER(PTR))).contents
    return c.WINFUNCTYPE(c.c_long, PTR, *types)(table[index])(thing, *arguments) & 0xFFFFFFFF


def _get(thing, index: int, *arguments, types=(), result=PTR):
    """What a method gives back through its last argument, or None"""
    value = result()
    failed = _call(thing, index, *arguments, c.byref(value), types=(*types, PTR)) & 0x80000000
    return None if failed or (result is PTR and not value.value) else value


def _number(thing, index: int) -> int:
    found = _get(thing, index, result=c.c_int)
    return 0 if found is None else found.value


class Elements:
    """Raises OSError if there is no UI Automation."""

    def __init__(self):
        ole, self.aut = c.WinDLL("ole32"), c.WinDLL("oleaut32")
        for f, result, arguments in ((ole.CoInitializeEx, c.c_long, [PTR, w.DWORD]), (ole.CoCreateInstance, c.c_long, [PTR, PTR, w.DWORD, PTR, c.POINTER(PTR)]),
                                     (self.aut.SysAllocString, PTR, [w.LPCWSTR]), (self.aut.SysFreeString, None, [PTR]), (self.aut.VariantClear, c.c_long, [PTR]),
                                     (self.aut.SafeArrayAccessData, c.c_long, [PTR, PTR]), (self.aut.SafeArrayUnaccessData, c.c_long, [PTR]),
                                     (self.aut.SafeArrayGetUBound, c.c_long, [PTR, w.UINT, PTR]), (self.aut.SafeArrayDestroy, c.c_long, [PTR])):
            f.restype, f.argtypes = result, arguments
        ole.CoInitializeEx(None, 0)
        self.a = PTR()  # IUIAutomation2, of Windows 8
        if ole.CoCreateInstance(_guid("e22ad333-b25f-460c-83d0-0581107395c9"), None, 1, _guid("34723aff-0c9d-49d0-9896-7ab52df8cd8a"), c.byref(self.a)) < 0:
            raise OSError("no UI Automation")
        _call(self.a, 59, 0, types=(c.c_int,))  # AutoSetFocus off: it does not give an element the focus before it presses it
        for setting in (61, 63):  # how long to wait for a program that hangs, or that shows a dialog: milliseconds
            _call(self.a, setting, 3000, types=(w.DWORD,))
        self._wanted = _get(self.a, 20)  # all that is read at once: one by one, a page takes seconds
        for of in (NAME, KIND, PLACE, FOCUS, CAN_FOCUS, ENABLED, AWAY, PASSWORD, INVOKE, SCROLLS, VALUE, EXPANDED, SELECTED, TOGGLED):
            _call(self._wanted, 3, of, types=(c.c_int,))
        self._controls = _get(self.a, 18)
        self._refs: dict[str, tuple[PTR, str]] = {}  # ref -> (element, its role)
        self._names: dict[tuple, str] = {}
        self._places: list[tuple[str, tuple, set]] = []  # of the last look: ref, box, what it is good for: press, scroll, type
        self._read: set[int] = set()  # windows that have told something

    def look(self, window, everything: bool = False) -> list[dict]:
        """[{"ref", "role", "name", "text", "states", "box"}] of what the window shows. Empty if the program does not tell.
        everything: also what is scrolled out of sight."""
        end = time.monotonic() + (0 if window.id in self._read else 3)
        while True:  # Chromium begins to tell about its page when it is asked for the first time
            found, whole = self._look(window, everything)
            if whole or time.monotonic() >= end:
                self._read.add(window.id)
                return tidy(found)
            time.sleep(0.2)

    def _look(self, window, everything: bool) -> tuple[list[dict], bool]:
        top = _get(self.a, 6, window.id, types=(w.HWND,))
        many = top and _get(top, 8, 4, self._controls, self._wanted, types=(c.c_int, PTR, PTR))  # 4: all below it
        places, found, page = [], [], False
        if not everything:  # what cannot be seen is not what lies at a place
            self._places = places
        if not many:
            return [], True
        browser = self._of(top, 30).startswith("Chrome_")  # its class
        left, top_, width, height = window.box
        for i in range(_number(many, 3)):
            e = _get(many, 4, i, types=(c.c_int,))
            if e is None:
                continue
            kind, r = _get(e, 53, result=c.c_int), _get(e, 75, result=w.RECT)
            if kind is None or r is None:  # it is gone already: a page makes its elements anew after a click
                _call(e, 2)
                continue
            role = NAMES[kind.value - 50000] if 0 <= kind.value - 50000 < len(NAMES) else "custom"
            box = (r.left, r.top, r.right - r.left, r.bottom - r.top)
            x, y = box[0] + box[2] // 2, box[1] + box[3] // 2
            page |= role == "document"
            name, value = self._of(e, 55), "" if self._value(e, PASSWORD) else self._value(e, VALUE) or ""
            field = role == "edit" or role in ("group", "custom") and name and self._value(e, CAN_FOCUS)  # rich text of a page is a group
            uses = {use for use, has in (("scroll", self._value(e, SCROLLS)), ("type", field), ("press", role in PRESSED or self._value(e, INVOKE))) if has}
            seen = everything or box[2] > 0 and box[3] > 0 and not self._value(e, AWAY) and left <= x < left + width and top_ <= y < top_ + height
            shown = field or role not in LAYOUT and (name or value)
            if not seen or len(found) >= (MAX_ALL if everything else MAX) or not (shown or uses):
                _call(e, 2)
                continue
            ref = self._ref(e, role)
            places.append((ref, box, uses))
            if not shown:
                continue  # only to scroll it
            states = [word for of, on, word in ((TOGGLED, 1, "checked"), (EXPANDED, 1, "expanded"), (FOCUS, True, "focused"), (SELECTED, True, "selected"), (ENABLED, False, "disabled"))
                      if self._value(e, of) == on]
            found.append({"ref": ref, "role": role, "name": name, "text": value[:5000 if everything else 300] if value != name else "", "states": states, "box": box})
        _call(many, 2)
        _call(top, 2)
        return found, page or not browser

    def _of(self, e, index: int, *most: int) -> str:
        text = _get(e, index, *most, types=(c.c_int,) * len(most))
        if text is None:
            return ""
        try:
            return c.wstring_at(text.value)
        finally:
            self.aut.SysFreeString(text)

    def _value(self, e, of: int):
        value = _get(e, 12, of, types=(c.c_int,), result=_Value)
        if value is None:
            return None
        try:
            if value.kind == 8:
                return c.wstring_at(value.data) if value.data else ""
            return bool(value.data & 0xFFFF) if value.kind == 11 else value.data & 0xFFFFFFFF if value.kind == 3 else None
        finally:
            self.aut.VariantClear(c.byref(value))

    def _ref(self, e, role: str) -> str:
        """The same element keeps its ref."""
        array, id = _get(e, 4), (len(self._names),)
        if array is not None:
            data, last = PTR(), c.c_long()
            self.aut.SafeArrayGetUBound(array, 1, c.byref(last))
            self.aut.SafeArrayAccessData(array, c.byref(data))
            id = tuple(c.cast(data, c.POINTER(c.c_int))[:last.value + 1])
            self.aut.SafeArrayUnaccessData(array)
            self.aut.SafeArrayDestroy(array)
        ref = self._names.setdefault(id, f"e{len(self._names) + 1}")
        if ref in self._refs:
            _call(self._refs[ref][0], 2)  # the newer one takes its place
        self._refs[ref] = e, role
        return ref

    def rename(self, ref: str, old: str) -> None:
        """The element gets the ref of one that is gone."""
        if old in self._refs:
            _call(self._refs[old][0], 2)
        self._refs[old] = self._refs.pop(ref)
        self._names.update({id: old for id, one in self._names.items() if one == ref})
        self._places[:] = [(old if one == ref else one, box, uses) for one, box, uses in self._places]

    def find(self, ref: str):
        return self._refs.get(ref, (None, ""))[0]

    def box(self, node) -> tuple[int, int, int, int] | None:
        r = _get(node, 43, result=w.RECT)
        return (r.left, r.top, r.right - r.left, r.bottom - r.top) if r is not None and r.right > r.left and r.bottom > r.top else None

    def at(self, x: int, y: int, use: str) -> str | None:
        """The smallest element at a place on the screen that one can press, scroll, or type into"""
        there = [(box[2] * box[3], ref) for ref, box, uses in self._places if use in uses and box[0] <= x < box[0] + box[2] and box[1] <= y < box[1] + box[3]]
        return min(there)[1] if there else None

    @staticmethod
    def _pattern(e, number: int):
        return _get(e, 16, number, types=(c.c_int,))

    def press(self, ref: str) -> bool:
        """Without any pointer. False if it has nothing to press."""
        e, role = self._refs[ref]
        if role in TEXTS:
            return False
        for number, index in ((10000, 3), (10015, 3), (10010, 3), (10005, 3)):  # invoke, toggle, select, expand
            if (pattern := self._pattern(e, number)) is None:
                continue
            if number == 10005 and (state := _get(pattern, 5, result=c.c_int)) is not None and state.value == 1:
                index = 4  # it is open: close it
            code = _call(pattern, index)
            _call(pattern, 2)
            if code < 0x80000000 or code == LATER:
                return True
        return False

    def fill(self, ref: str, text: str) -> bool:
        """Replace what a field holds. True only if it holds the text afterwards."""
        pattern = self._pattern(self._refs[ref][0], 10002)
        if pattern is None:
            return False
        words = self.aut.SysAllocString(text)
        failed = _call(pattern, 3, words, types=(PTR,)) & 0x80000000
        self.aut.SysFreeString(words)
        time.sleep(0.05)
        good = not failed and self._of(pattern, 4) == text
        _call(pattern, 2)
        return good

    def mark(self, ref: str) -> bool:
        """Select all that a field holds, so that what is typed next takes its place."""
        pattern = self._pattern(self._refs[ref][0], 10014)
        everything = pattern and _get(pattern, 7)
        if not everything or _call(everything, 16) >= 0x80000000:
            return False
        wanted = self._of(everything, 12, 100)
        for _ in range(10):  # a page does it a little later, or not at all
            parts = _get(pattern, 5)
            if parts and _number(parts, 3) and (first := _get(parts, 4, 0, types=(c.c_int,))) and self._of(first, 12, 100) == wanted:
                return True
            time.sleep(0.02)
        return False

    def scroll(self, ref: str, direction: str, steps: int) -> bool:
        """True if it can move at all. A step is about three lines."""
        pattern = self._pattern(self._refs[ref][0], 10004)
        if pattern is None:
            return False
        large, how = steps >= 5, {"up": (2, 1), "down": (2, 4), "left": (1, 2), "right": (4, 2)}[direction]  # 2: not in this direction
        sizes = [({1: 0, 4: 3}.get(one, one) if large else one) for one in how]  # from a little to a page
        codes = [_call(pattern, 3, *sizes, types=(c.c_int, c.c_int)) for _ in range(max(1, round(steps / 5)) if large else steps)]
        return codes[0] < 0x80000000
