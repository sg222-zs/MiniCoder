"""Windows of an X11 desktop: seeing them and acting on them, without touching the user's mouse and keyboard.

An X11 client can send a mouse or keyboard event straight to one window. Chrome, Electron, Qt and the older toolkits take
it like a real one, also when the window is covered; the pointer does not move, and the user's keyboard stays where it
is. Before the first event the window is told that it has the focus, or Chrome would go and take it.

GTK 3 and 4 do not listen to such events. A program that we start does, through ENVIRONMENT. For those that are open already
there is elements.py. What is left, like a canvas in GTK or a game, needs `takeover`: the user's own pointer and
keyboard for a moment, put back afterwards. The tool asks the user before that.

Never make a second pointer for this (XInput 2, "MPX"), though it looks like the clean way. It was tried on 2026-12-22: as long
as it exists, Chrome and Electron take no keys from the user; when it is removed, Qt 6 programs crash; when it is
disabled, the X server itself crashed, and with it goes everything that is open.
"""

import ctypes as c
import fcntl
import os
import shutil
import subprocess
import time
from contextlib import contextmanager, suppress
from ctypes import POINTER, byref, c_char_p, c_int, c_long, c_uint, c_ulong, c_void_p
from pathlib import Path

from . import ComputerError
from .pictures import Sight, Window

ENVIRONMENT = {
    "ACCESSIBILITY_ENABLED": "1",  # for Chrome and Electron, see start()
    "GDK_CORE_DEVICE_EVENTS": "1", "QT_XCB_NO_XI2": "1",  # with these GTK 3, and the wheel in Qt, take sent events
    "DESKTOP_STARTUP_ID": "pocket-harness_TIME1",  # started long ago: so the window manager leaves the keyboard to the user's window
}
_HANDLERS: list = []
UNICODE = 0x1000000  # + the character: a key symbol for each
KEYS = {
    "ctrl": "Control_L", "control": "Control_L", "alt": "Alt_L", "shift": "Shift_L", "super": "Super_L", "meta": "Super_L", "win": "Super_L",
    "enter": "Return", "return": "Return", "esc": "Escape", "escape": "Escape", "tab": "Tab", "space": "space", "backspace": "BackSpace",
    "delete": "Delete", "del": "Delete", "insert": "Insert", "home": "Home", "end": "End", "pageup": "Prior", "pagedown": "Next",
    "up": "Up", "down": "Down", "left": "Left", "right": "Right", "menu": "Menu",
}
MASKS = {"Shift_L": 1, "Control_L": 4, "Alt_L": 8, "Super_L": 64}
BUTTONS = {"left": 1, "middle": 2, "right": 3}
WHEEL = {"up": 4, "down": 5, "left": 6, "right": 7}
KEY_PRESS, KEY_RELEASE, BUTTON_PRESS, BUTTON_RELEASE, MOTION, ENTER, FOCUS_IN, FOCUS_OUT = 2, 3, 4, 5, 6, 7, 9, 10


class _Image(c.Structure):
    _fields_ = [(n, c_int) for n in ("width", "height", "xoffset", "format")] + [("data", c_void_p)] + [
        (n, c_int) for n in ("byte_order", "unit", "bit_order", "pad", "depth", "stride", "bits")]


class _Attributes(c.Structure):
    _fields_ = [(n, c_int) for n in ("x", "y", "width", "height", "border", "depth")] + [("visual", c_void_p), ("root", c_ulong)] + [
        (n, c_int) for n in ("kind", "bit_gravity", "win_gravity", "backing")] + [("planes", c_ulong), ("pixel", c_ulong), ("save_under", c_int),
        ("colormap", c_ulong), ("installed", c_int), ("map_state", c_int), ("all_events", c_long), ("events", c_long), ("dont", c_long),
        ("override", c_int), ("screen", c_void_p)]


class _Error(c.Structure):
    _fields_ = [("type", c_int), ("display", c_void_p), ("resource", c_ulong), ("serial", c_ulong), ("code", c.c_ubyte),
                ("request", c.c_ubyte), ("minor", c.c_ubyte)]


class _Modifiers(c.Structure):
    _fields_ = [("per", c_int), ("keys", POINTER(c.c_ubyte))]


class _Idle(c.Structure):
    _fields_ = [("window", c_ulong), ("state", c_int), ("kind", c_int), ("until", c_ulong), ("idle", c_ulong), ("events", c_ulong)]


class _Input(c.Structure):
    """A key, a button or a motion. Entering a window is the same up to `state`, see _enter()."""
    _fields_ = [("type", c_int), ("serial", c_ulong), ("sent", c_int), ("display", c_void_p), ("window", c_ulong), ("root", c_ulong), ("child", c_ulong),
                ("time", c_ulong), ("x", c_int), ("y", c_int), ("x_root", c_int), ("y_root", c_int), ("state", c_uint), ("detail", c_uint), ("same_screen", c_int),
                ("focus", c_int), ("more", c_uint), ("padding", c_long * 12)]


class _Focus(c.Structure):
    _fields_ = [("type", c_int), ("serial", c_ulong), ("sent", c_int), ("display", c_void_p), ("window", c_ulong), ("mode", c_int), ("detail", c_int),
                ("padding", c_long * 18)]


def _library(name: str, signatures: dict):
    library = c.CDLL(name)
    for function, (result, *arguments) in signatures.items():
        f = getattr(library, function)
        f.restype, f.argtypes = result, arguments
    return library


_D, _W, _I, _U, _P = c_void_p, c_ulong, c_int, c_uint, POINTER


class Desktop(Sight):
    def __init__(self):
        super().__init__()
        self.x = _library("libX11.so.6", {
            "XOpenDisplay": (_D, c_char_p), "XDefaultRootWindow": (_W, _D), "XSync": (_I, _D, _I), "XFree": (_I, _D), "XInternAtom": (_W, _D, c_char_p, _I),
            "XGetWindowProperty": (_I, _D, _W, _W, c_long, c_long, _I, _W, _P(_W), _P(_I), _P(_W), _P(_W), _P(_D)),
            "XTranslateCoordinates": (_I, _D, _W, _W, _I, _I, _P(_I), _P(_I), _P(_W)), "XGetWindowAttributes": (_I, _D, _W, _P(_Attributes)),
            "XQueryTree": (_I, _D, _W, _P(_W), _P(_W), _P(_P(_W)), _P(_U)), "XGetImage": (_P(_Image), _D, _W, _I, _I, _U, _U, _W, _I),
            "XDestroyImage": (_I, _P(_Image)), "XFreePixmap": (_I, _D, _W), "XSendEvent": (_I, _D, _W, _I, c_long, _D),
            "XStringToKeysym": (_W, c_char_p), "XKeysymToKeycode": (c.c_ubyte, _D, _W), "XDisplayKeycodes": (_I, _D, _P(_I), _P(_I)),
            "XGetKeyboardMapping": (_P(_W), _D, c.c_ubyte, _I, _P(_I)), "XChangeKeyboardMapping": (_I, _D, _I, _I, _P(_W), _I),
            "XQueryPointer": (_I, _D, _W, _P(_W), _P(_W), _P(_I), _P(_I), _P(_I), _P(_I), _P(_U)), "XGetInputFocus": (_I, _D, _P(_W), _P(_I)),
            "XSetErrorHandler": (_D, _D), "XQueryKeymap": (_I, _D, c.c_char * 32),
            "XGrabPointer": (_I, _D, _W, _I, _U, _I, _I, _W, _W, _W), "XUngrabPointer": (_I, _D, _W), "XGetModifierMapping": (_P(_Modifiers), _D), "XFreeModifiermap": (_I, _P(_Modifiers))})
        self.test = _library("libXtst.so.6", {
            "XTestFakeMotionEvent": (_I, _D, _I, _I, _I, _W), "XTestFakeButtonEvent": (_I, _D, _U, _I, _W), "XTestFakeKeyEvent": (_I, _D, _U, _I, _W)})
        self.composite = _library("libXcomposite.so.1", {
            "XCompositeRedirectWindow": (None, _D, _W, _I), "XCompositeNameWindowPixmap": (_W, _D, _W)})
        self._failed = 0
        self._handler = c.CFUNCTYPE(c_int, c_void_p, _P(_Error))(self._on_error)  # Xlib's own one ends the process
        _HANDLERS.append(self._handler)  # X calls the latest one also when its Desktop is gone
        self.x.XSetErrorHandler(c.cast(self._handler, c_void_p))
        self.display = self.x.XOpenDisplay(None)
        if not self.display:
            raise ComputerError("the X server cannot be reached")
        self.root = self.x.XDefaultRootWindow(self.display)
        self._told: set[int] = set()  # windows that were told to have the focus
        self._owed = 0  # the user's window, while another one is active because it has a menu open after a takeover
        self._plain: dict[str, tuple[int, int]] = {}
        self._input_method = any(name in os.environ.get(variable, "") for variable in ("XMODIFIERS", "GTK_IM_MODULE") for name in ("fcitx", "ibus"))
        self._past_key = 0
        self._past = self._free_modifier()
        self._idle = self._idle_clock()
        self._toolkits: dict[int, str] = {}  # process -> what it is made with
        self._typing: dict[str, int] = {}  # character -> the spare key it is on now

    # -- the X server ------------------------------------------------------------------

    def _on_error(self, _display, event) -> int:
        self._failed = event.contents.code
        return 0

    def _sync(self) -> int:
        """Wait until the server has done everything. Returns the error since the last time, 0 for none."""
        self.x.XSync(self.display, 0)
        failed, self._failed = self._failed, 0
        return failed

    def _free_modifier(self) -> int:
        """Mod3, if this keyboard has no use for it. Input methods for Chinese (tried with fcitx 5) leave alone what is pressed with it, and
        programs do not care: so a comma stays a comma, and letters do not end up in the list of candidates."""
        if not self._input_method:
            return 0
        found = self.x.XGetModifierMapping(self.display)
        per = found.contents.per
        keys = [k for k in found.contents.keys[5 * per:6 * per] if k]
        self.x.XFreeModifiermap(found)
        only_fifth_level = all(self._symbols(k, k)[k][0] == 0xFE11 for k in keys)  # it is there on every keyboard, but few have such a level
        has_fifth_level = any(any(on[6:]) for on in self._symbols(24, 61).values())  # the letters
        self._past_key = keys[0] if keys else 0
        return 0x20 if only_fifth_level and not has_fifth_level else 0

    def _idle_clock(self):
        """A function that says for how many seconds the user has not touched anything. What we send does not count. None: unknown."""
        try:
            saver = _library("libXss.so.1", {"XScreenSaverAllocInfo": (_P(_Idle),), "XScreenSaverQueryInfo": (_I, _D, _W, _P(_Idle))})
        except OSError:
            return None
        info = saver.XScreenSaverAllocInfo()
        return lambda: info.contents.idle / 1000 if saver.XScreenSaverQueryInfo(self.display, self.root, info) else None

    def let_user_finish(self, most: float = 8) -> None:
        """An input method has one focus for the whole desktop. When our window gets it, what the user is just composing breaks off. So wait
        until their list of candidates is closed, and they have paused."""
        if not self._input_method:
            return
        end, seen = time.monotonic() + most, False
        while time.monotonic() < end:
            if self._composing():
                seen = True
            elif not self._types():
                return
            elif not seen:  # between two words there is no list. If none comes now, it is plain typing, which nothing can break off
                watch = time.monotonic() + 0.35
                while not seen and time.monotonic() < watch:
                    time.sleep(0.02)
                    seen = self._composing()
                if not seen:
                    return
            time.sleep(0.05)

    def _types(self) -> bool:
        """Is the user pressing keys? The idle time also counts the mouse, so if something was touched, watch for a moment."""
        if self._idle is None or (idle := self._idle()) > 0.5:
            return False
        pointer, keys = self.where(), (c.c_char * 32)()
        for _ in range(30):
            time.sleep(0.01)
            self.x.XQueryKeymap(self.display, keys)
            before, idle, was, pointer = idle, self._idle(), pointer, self.where()
            if any(keys.raw) or (idle < before and pointer == was):
                return True
        return False

    def _composing(self) -> bool:
        return any((a := self._attributes(w)) is not None and a.override and a.map_state == 2 and a.width > 4
                   and any(name in bytes(self._property(w, "WM_CLASS") or b"").lower() for name in (b"fcitx", b"ibus")) for w in self._tree(self.root)[1])

    def _atom(self, name: str) -> int:
        return self.x.XInternAtom(self.display, name.encode(), 0)

    def _property(self, window: int, name: str):
        """A list of numbers, or bytes."""
        kind, size, count, left, data = c_ulong(), c_int(), c_ulong(), c_ulong(), c_void_p()
        self.x.XGetWindowProperty(self.display, window, self._atom(name), 0, 1 << 16, 0, 0, byref(kind), byref(size), byref(count), byref(left), byref(data))
        if not data:
            return []
        try:
            if size.value == 32:
                return c.cast(data, POINTER(c_ulong))[:count.value]
            return c.string_at(data, count.value)
        finally:
            self.x.XFree(data)

    def _ask_manager(self, window: int, message: str, *values: int) -> None:
        """What only the window manager does, by the rules that taskbars go by."""
        event = (c_long * 24)()
        event[0], event[4], event[5], event[6] = 33, window, self._atom(message), 32  # ClientMessage
        event[7:7 + len(values)] = values
        self.x.XSendEvent(self.display, self.root, 0, 0x180000, byref(event))
        self._sync()

    def _attributes(self, window: int) -> _Attributes | None:
        found = _Attributes()
        ok = self.x.XGetWindowAttributes(self.display, window, byref(found))
        return found if ok and not self._sync() else None

    def _box(self, window: int) -> tuple[int, int, int, int]:
        a, x, y, child = self._attributes(window), c_int(), c_int(), c_ulong()
        if a is None:
            raise ComputerError("this window is gone. Use action=apps to see what is open")
        self.x.XTranslateCoordinates(self.display, window, self.root, 0, 0, byref(x), byref(y), byref(child))
        return x.value, y.value, a.width, a.height

    def _tree(self, window: int) -> tuple[int, list[int]]:
        """(its parent, its children from the lowest to the topmost)"""
        root, parent, children, count = c_ulong(), c_ulong(), POINTER(c_ulong)(), c_uint()
        if not self.x.XQueryTree(self.display, window, byref(root), byref(parent), byref(children), byref(count)):
            return 0, []
        found = children[:count.value]
        if children:
            self.x.XFree(c.cast(children, c_void_p))
        return parent.value, found

    def _frame(self, window: int) -> int:
        """The window manager puts each window into one of its own, with the title bar."""
        while (parent := self._tree(window)[0]) not in (0, self.root):
            window = parent
        return window

    # -- windows -----------------------------------------------------------------------

    def windows(self) -> list[Window]:
        """From the lowest to the topmost."""
        found = []
        for w in self._property(self.root, "_NET_CLIENT_LIST_STACKING") or self._property(self.root, "_NET_CLIENT_LIST"):
            a = self._attributes(w)
            if a is None:
                continue
            names = bytes(self._property(w, "WM_CLASS") or b"").split(b"\0")
            title = bytes(self._property(w, "_NET_WM_NAME") or self._property(w, "WM_NAME") or b"").decode("utf-8", "replace")
            pid = (self._property(w, "_NET_WM_PID") or [0])[0]
            app = (names[1] if len(names) > 1 else names[0]).decode("utf-8", "replace") or _program(pid)
            found.append(Window(w, app, title, pid, self._box(w), a.map_state != 2))
        self._sync()
        return found

    def window(self, id: int) -> Window:
        found = next((w for w in self.windows() if w.id == id), None)
        if found is None:
            raise ComputerError(f"there is no window {id}. Use action=apps to see what is open")
        return found

    def _popups(self, window: Window) -> list[int]:
        """Its open menus and lists: windows that the manager does not know. Ids tell which connection made them."""
        return [w for w in self._tree(self.root)[1] if w >> 21 == window.id >> 21
                and (a := self._attributes(w)) is not None and a.override and a.map_state == 2 and a.kind == 1 and a.width > 4 and a.height > 4]

    def active(self) -> int:
        return (self._property(self.root, "_NET_ACTIVE_WINDOW") or [0])[0]

    def activate(self, window: int) -> None:
        self._ask_manager(window, "_NET_ACTIVE_WINDOW", 2, 0, 0)

    def show(self, window: Window) -> Window:
        """Get a minimized window, or one of another workspace, to where it has pixels: behind the user's."""
        if not window.hidden:
            return window
        before = self.active()
        self._ask_manager(window.id, "_NET_WM_DESKTOP", (self._property(self.root, "_NET_CURRENT_DESKTOP") or [0])[0], 2)
        self.activate(window.id)
        end = time.monotonic() + 1.5
        while (shown := self.window(window.id)).hidden and time.monotonic() < end:
            time.sleep(0.05)
        self.give_back(before)
        if shown.hidden:
            raise ComputerError("this window is minimized and does not come back")
        time.sleep(0.2)  # it draws itself
        return shown

    def give_back(self, window: int) -> None:
        """The user's window is the active one again, if another has taken that."""
        for _ in range(10):
            if not window or self.active() == window or self._attributes(window) is None:
                return
            self.activate(window)
            time.sleep(0.03)

    def start(self, entry: dict) -> None:
        """Chrome and Electron tell what is in their windows only if they are asked to when they start. Never switch it on for the whole
        desktop (org.a11y.Status): the user's own programs would become slower, and the setting stays."""
        command = entry["command"]
        if is_chromium(command[0]):
            command = [command[0], "--force-renderer-accessibility", *command[1:]]
        subprocess.Popen(command, start_new_session=True, cwd=Path.home(), env={**os.environ, **ENVIRONMENT}, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def runs(self, entry: dict) -> bool:
        """Is there a process of this program of the menu, also without a window?"""
        wanted = {Path(entry["command"][0]).name, entry["app"]}
        for folder in Path("/proc").glob("[0-9]*"):
            with suppress(OSError):
                first = (folder / "cmdline").read_bytes().split(b"\0")[0].decode("utf-8", "replace")
                if first and Path(first.split(" ")[0]).name in wanted:  # Electron writes all of it into the first
                    return True
        return False

    def keeps_front(self) -> bool:
        return True

    def toolkit(self, window: Window) -> str:
        """What the program is made with: "Chromium" (also Electron), "GTK 3", "GTK 4" or "" for all others."""
        if window.pid not in self._toolkits:
            try:
                used = Path(f"/proc/{window.pid}/maps").read_text(errors="replace")
            except OSError:
                return ""  # then we shall see
            self._toolkits[window.pid] = next((name for part, name in (  # Chromium loads GTK too, only for its dialogs
                ("_100_percent.pak", "Chromium"), ("libgtk-4", "GTK 4"), ("libgtk-3", "GTK 3")) if part in used), "")
        return self._toolkits[window.pid]

    def ignores(self, window: Window) -> str | None:
        """The toolkit, if the program does not take sent events."""
        toolkit = self.toolkit(window)
        if toolkit == "GTK 3":
            try:
                return None if b"GDK_CORE_DEVICE_EVENTS=1" in Path(f"/proc/{window.pid}/environ").read_bytes() else toolkit
            except OSError:
                return None
        return toolkit if toolkit == "GTK 4" else None

    # -- pictures ----------------------------------------------------------------------

    def _raw(self, window: Window) -> list[tuple[tuple[int, int, int, int], bytes]]:
        """[(its box on the screen, four bytes for each pixel)] of the window and its open menus. Also if other windows cover it."""
        return [(box, self._pixels(w, *box)) for w in (window.id, *self._popups(window)) for box in [self._box(w)]]

    def _pixels(self, window: int, x: int, y: int, width: int, height: int) -> bytes:
        frame = self._frame(window)
        fx, fy, _, _ = self._box(frame)
        border = self._attributes(frame).border
        self._sync()
        pixmap = self.composite.XCompositeNameWindowPixmap(self.display, frame)
        if self._sync():  # no compositor: then we keep what is covered
            self.composite.XCompositeRedirectWindow(self.display, frame, 0)
            self._sync()
            time.sleep(0.3)  # the program paints the parts that were covered
            pixmap = self.composite.XCompositeNameWindowPixmap(self.display, frame)
            if self._sync():
                raise ComputerError("the window cannot be photographed")
        image = self.x.XGetImage(self.display, pixmap, x - fx + border, y - fy + border, width, height, 0xFFFFFFFF, 2)
        self._sync()
        self.x.XFreePixmap(self.display, pixmap)
        if not image:
            raise ComputerError("the window cannot be photographed")
        try:
            i = image.contents
            if i.bits != 32:
                raise ComputerError(f"a screen with {i.bits} bits for each pixel is not supported")
            return c.string_at(i.data, i.stride * height)
        finally:
            self.x.XDestroyImage(image)

    # -- acting ------------------------------------------------------------------------

    @contextmanager
    def acting(self, window: Window, takeover: bool = False):
        """One action at a time, also with other conversations."""
        with (Path(os.environ.get("XDG_RUNTIME_DIR") or Path.home()) / ".pocket-harness-computer").open("w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if window.id != self.active():
                self.let_user_finish()
            self.takeover, self.still = takeover, 0.2
            theirs = self._owed or self.active()
            pointer = self.where()
            if takeover:
                self._activate_for_real(window)
            elif self.active() != window.id:
                self._tell_focus(window.id, True)
            first = self._look(window)
            try:
                yield
            finally:
                self.takeover = False
                if takeover:
                    time.sleep(0.03)
                    self.test.XTestFakeMotionEvent(self.display, -1, *pointer, 0)
                    self._sync()
                self.settled(window, still=self.still, active=0 if takeover else theirs, first=first)
                # a menu closes when its window is no longer the active one. So the user's has to wait for that
                self._owed = theirs if takeover and theirs != window.id and self._popups(window) else 0
                if not self._owed:
                    self.give_back(theirs)

    def _activate_for_real(self, window: Window) -> None:
        focus, how, end = c_ulong(), c_int(), time.monotonic() + 1
        self.activate(window.id)
        while time.monotonic() < end:
            time.sleep(0.02)
            self.x.XGetInputFocus(self.display, byref(focus), byref(how))
            if self.active() == window.id and focus.value >> 21 == window.id >> 21:
                time.sleep(0.05)
                return

    def _tell_focus(self, window: int, has: bool) -> None:
        event = _Focus(FOCUS_IN if has else FOCUS_OUT, 0, 1, self.display, window, 0, 3)
        self.x.XSendEvent(self.display, window, 0, 0, byref(event))
        self._sync()
        (self._told.add if has else self._told.discard)(window)

    def where(self) -> tuple[int, int]:
        """The user's pointer."""
        a, b, x, y, i, j, mask = c_ulong(), c_ulong(), c_int(), c_int(), c_int(), c_int(), c_uint()
        self.x.XQueryPointer(self.display, self.root, byref(a), byref(b), byref(x), byref(y), byref(i), byref(j), byref(mask))
        return x.value, y.value

    def _under(self, window: Window, x: int, y: int) -> int:
        """The window that gets a click there: an open menu, or the innermost one."""
        def has(w: int) -> bool:
            left, top, width, height = self._box(w)
            return left <= x < left + width and top <= y < top + height

        found = next((w for w in (*reversed(self._popups(window)), window.id) if has(w)), None)
        if found is None:
            raise ComputerError("this place is outside of the window. Coordinates go from 0 to 1000 across and down its last picture")
        while inner := next((w for w in reversed(self._tree(found)[1]) if (a := self._attributes(w)) and a.map_state == 2 and a.kind == 1 and has(w)), None):
            found = inner
        return found

    def _send(self, kind: int, window: int, x: int, y: int, detail: int = 0, state: int = 0) -> None:
        """x, y: on the screen."""
        left, top, _, _ = self._box(window)
        now = int(time.monotonic() * 1000) & 0xFFFFFFFF  # the server's clock. With 0, two clicks would be a double click
        event = _Input(kind, 0, 1, self.display, window, self.root, 0, now, x - left, y - top, x, y, state, detail, 1)
        if kind == ENTER:  # its fields after the place: mode, detail, same_screen, focus, state
            event.state, event.detail, event.same_screen, event.focus = 0, 3, 1, 1
        self.x.XSendEvent(self.display, window, 1, 0, byref(event))
        if self._sync():
            raise ComputerError("the window does not take this")

    def _aim(self, window: Window, x: int, y: int) -> int:
        self.clicked = x, y
        under = self._under(window, x, y)
        if self.takeover:
            self.test.XTestFakeMotionEvent(self.display, -1, x, y, 0)
            self._sync()
        else:
            self._send(ENTER, under, x, y)
            self._send(MOTION, under, x, y)
        time.sleep(0.02)
        return under

    def _button(self, under: int, x: int, y: int, button: int, down: bool) -> None:
        if self.takeover:
            self.test.XTestFakeButtonEvent(self.display, button, down, 0)
            self._sync()
        else:
            self._send(BUTTON_PRESS if down else BUTTON_RELEASE, under, x, y, button, 0 if down else 0x80 << button)

    @contextmanager
    def _undisturbed(self):
        """While a button is down. Chrome grabs the pointer then, and with that the X server tells it where the user's pointer really is: a
        page saw it jump there, sliders went along and menus closed. So we hold it for these moments, and Chrome gets nothing."""
        if not self.takeover:
            self.x.XGrabPointer(self.display, self.root, 1, 0, 1, 1, 0, 0, 0)
            self._sync()
        try:
            yield
        finally:
            if not self.takeover:
                time.sleep(0.01)  # it has to have seen the release
                self.x.XUngrabPointer(self.display, 0)
                self._sync()

    def click(self, window: Window, x: int, y: int, button: str = "left", count: int = 1) -> None:
        self._press(window, x, y, BUTTONS[button], count)

    def hover(self, window: Window, x: int, y: int) -> None:
        """Nothing is pressed: for menus and hints that open under the pointer."""
        self._aim(window, x, y)

    def scroll(self, window: Window, x: int, y: int, direction: str, steps: int) -> None:
        self._press(window, x, y, WHEEL[direction], steps)

    def _press(self, window: Window, x: int, y: int, button: int, count: int) -> None:
        under = self._aim(window, x, y)
        with self._undisturbed():
            for _ in range(count):
                self._button(under, x, y, button, True)
                time.sleep(0.015)
                self._button(under, x, y, button, False)
                time.sleep(0.015)

    def drag(self, window: Window, start: tuple[int, int], end: tuple[int, int]) -> None:
        under = self._aim(window, *start)
        with self._undisturbed():
            self._button(under, *start, 1, True)
            x, y = start
            try:
                for step in range(1, 21):  # programs want to see it move
                    time.sleep(0.03 if self.takeover else 0.012)  # what is dragged between programs needs more time
                    x, y = (round(a + (b - a) * step / 20) for a, b in zip(start, end))
                    if self.takeover:
                        self.test.XTestFakeMotionEvent(self.display, -1, x, y, 0)
                        self._sync()
                    else:
                        self._send(MOTION, under, x, y, 0, 0x100)  # the left button is down
                time.sleep(0.3 if self.takeover else 0.03)
            finally:
                self._button(under, x, y, 1, False)

    def _code(self, window: Window, code: int, state: int) -> None:
        if self.takeover:
            held = [self.x.XKeysymToKeycode(self.display, self.x.XStringToKeysym(name.encode())) for name, mask in MASKS.items() if state & mask]
            held += [self._past_key] if state & self._past and self._past_key else []
            for key, down in [(k, 1) for k in (*held, code)] + [(k, 0) for k in (code, *reversed(held))]:
                self.test.XTestFakeKeyEvent(self.display, key, down, 0)
            self._sync()
        else:
            left, top, _, _ = window.box
            self._send(KEY_PRESS, window.id, left + 1, top + 1, code, state)
            self._send(KEY_RELEASE, window.id, left + 1, top + 1, code, state)

    def key(self, window: Window, chord: str) -> None:
        """ctrl+s, Return, F5"""
        *held, last = [k.strip() for k in chord.split("+")] if chord.strip("+") else [chord]
        state = 0
        for name in held:
            if KEYS.get(name.lower()) not in MASKS:
                raise ComputerError(f"{name!r} is not a key to hold: ctrl, alt, shift or super")
            state |= MASKS[KEYS[name.lower()]]
        name = KEYS.get(last.lower(), last or "+")
        symbol = ord(name) if len(name) == 1 else self.x.XStringToKeysym(name.encode())
        code = self.x.XKeysymToKeycode(self.display, symbol) if symbol else 0
        if not code:
            raise ComputerError(f"there is no key {last!r}. Names are like ctrl+s, Return, F5, pagedown; for text use action=type")
        on = self._symbols(code, code)[code]
        if on[0] != symbol and on[1:2] == [symbol]:
            state |= 1  # it takes shift
        self._code(window, code, state)

    def _symbols(self, low: int, high: int) -> dict[int, list[int]]:
        """What is on the keys."""
        per = c_int()
        table = self.x.XGetKeyboardMapping(self.display, low, high - low + 1, byref(per))
        try:
            return {k: table[(k - low) * per.value:(k - low + 1) * per.value] for k in range(low, high + 1)}
        finally:
            self.x.XFree(c.cast(table, c_void_p))

    def write(self, window: Window, text: str, instead: bool = False) -> None:
        """Any character, whatever the keyboard layout is: those that are on no key are put on one that no keyboard has. They stay
        there for the next text, see park(). instead: of all that the field holds."""
        text = text.replace("\r\n", "\n")
        plain = self._plain_keys()
        if self.toolkit(window) == "Chromium" and not self.takeover and (instead or text[0] not in plain):
            # Some pages, like ChatGPT, put the cursor into their field when a key comes while it is nowhere, and add that key
            # themselves. For a character that is on no key they get no name, and the first one was lost. So a real key wakes the page
            self._code(window, *plain["1"])
            time.sleep(0.08)
            if not instead:
                self.key(window, "BackSpace")
        if instead:
            self.key(window, "ctrl+a")
        self.still = 0.35  # it comes letter by letter, after the click into the field
        enter, tab = (self.x.XKeysymToKeycode(self.display, symbol) for symbol in (0xFF0D, 0xFF09))
        while text:
            part, wanted = 0, dict.fromkeys(())
            room = len(self._spare())
            for ch in text:  # as many as there are keys for
                if ch not in "\n\t" and ch not in plain and ch not in wanted:
                    if len(wanted) == room:
                        break
                    wanted[ch] = None
                part += 1
            if not part:
                raise ComputerError("this keyboard layout has no free key to type with")
            self._put_on_keys(wanted)
            for ch in text[:part]:
                self._code(window, *((enter, 0) if ch == "\n" else (tab, 0) if ch == "\t" else plain.get(ch) or (self._typing[ch], self._past)))
                time.sleep(0.004)
            text = text[part:]
            if text:
                time.sleep(0.1)  # those keys are still to be read

    def _plain_keys(self) -> dict[str, tuple[int, int]]:
        """The characters of this keyboard layout that are plain ASCII: (key, state). They come from the real keys, since some programs look
        at those: a file dialog of GTK takes a path after the slash key."""
        if not self._plain:
            low, high = c_int(), c_int()
            self.x.XDisplayKeycodes(self.display, byref(low), byref(high))
            for code, on in reversed(self._symbols(low.value, high.value).items()):  # the letters win over the keypad
                for state, symbol in enumerate(on[:2]):
                    if 32 <= symbol < 127:
                        self._plain[chr(symbol)] = code, state | self._past
        return self._plain

    def _spare(self) -> list[int]:
        """Keys without a meaning, and those that have one of ours, also from a process that has died."""
        low, high = c_int(), c_int()
        self.x.XDisplayKeycodes(self.display, byref(low), byref(high))
        return spare_keys(self._symbols(low.value, high.value))

    def _put_on_keys(self, wanted) -> None:
        missing = [ch for ch in wanted if ch not in self._typing]
        if not missing:
            return
        free = [k for k in self._spare() if k not in self._typing.values()]
        old = [ch for ch in self._typing if ch not in wanted]
        while len(free) < len(missing):
            free.append(self._typing.pop(old.pop()))
        for ch, code in zip(missing, free):
            self._map(code, UNICODE | ord(ch))
            self._typing[ch] = code
        self._sync()
        time.sleep(0.12)  # every program reads the new layout

    def _map(self, code: int, symbol: int) -> None:
        self.x.XChangeKeyboardMapping(self.display, code, 2, (c_ulong * 2)(symbol, symbol), 1)

    def rest(self) -> None:
        """The model is thinking, which can take a minute. The user gets back what they may need: the spare keys, and their keyboard if a menu
        still has it. But our windows go on believing that they have the focus: a menu closes when that ends, and the next click came too late."""
        for code in self._typing.values():
            self._map(code, 0)
        self._typing.clear()
        self.give_back(self._owed)
        self._owed = 0
        self._sync()

    def park(self) -> None:
        """At the end nothing of ours is left on the desktop."""
        self.rest()
        for window in [w for w in self._told if w != self.active()]:
            self._tell_focus(window, False)
        self._told.clear()


def spare_keys(symbols: dict[int, list[int]]) -> list[int]:
    """Never one that means something to the user: the keys for volume and media have symbols above those of Unicode."""
    return [k for k in sorted(symbols, reverse=True) if not any(on := symbols[k]) or (UNICODE < on[0] <= UNICODE + 0x10FFFF and set(on) <= {on[0], 0})]


def is_chromium(program: str) -> bool:
    """Is it Chrome, or made with Electron? By a file that lies next to all of them."""
    found = shutil.which(program)
    folder = Path(found).resolve().parent if found else None
    return folder is not None and any((place / "chrome_100_percent.pak").is_file() for place in (folder, folder.parent))


def _program(pid: int) -> str:
    try:
        return Path(f"/proc/{pid}/comm").read_text().strip() or "unknown"
    except OSError:
        return "unknown"
