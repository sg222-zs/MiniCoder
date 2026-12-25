"""Windows of a Windows desktop: seeing them and acting on them, without touching the user's mouse and keyboard.

A message can be sent straight to one window. Chrome, Electron and the classic programs take it like real input, also when the window is
covered. Chrome is told first that it is the active window. WPF, WinUI and programs of the Store do not listen to messages: there uia.py
presses and fills by name. What is left needs `takeover`: the user's own pointer and keyboard for a moment. All of it was tried on
Windows 11 with Chrome 159, on 2026-12-22. The three things that took longest to find:

1. A covered Chrome stops painting, and hides its page from UI Automation too. It goes on while the taskbar shows its small pictures, and
   takes any window of that class for them: see Pixels.
2. With a click Chrome comes to the front by itself. Windows prevents that while the user types, unless ForegroundLockTimeout is 0, as some
   tools set it. Then Desktop._protect() switches it on while we act, only if the user has allowed it, and _unprotect() off again.
   Bringing the user's window back instead does not work well: menus close, and letters get lost.
3. ctrl, alt and shift are never in a message. Programs ask Windows for the real keyboard. So most shortcuts need takeover.

Never use AttachThreadInput or synthetic touch and pens for this: the first shares the user's keyboard state, the second moves their pointer.
"""

import ctypes as c
import os
import struct
import threading
import time
from contextlib import contextmanager, nullcontext
from ctypes import byref
from ctypes import wintypes as w
from pathlib import Path

from . import ComputerError
from .pictures import Sight, Window

SIZE, LONG, PTR = c.c_size_t, c.c_ssize_t, c.c_void_p
GUARD = 200_000  # milliseconds after the user has typed in which no program may come to the front: what Windows comes with
KEYS = {
    "ctrl": 0x11, "control": 0x11, "alt": 0x12, "shift": 0x10, "super": 0x5B, "meta": 0x5B, "win": 0x5B, "enter": 0x0D, "return": 0x0D, "esc": 0x1B, "escape": 0x1B,
    "tab": 0x09, "space": 0x20, "backspace": 0x08, "delete": 0x2E, "del": 0x2E, "insert": 0x2D, "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22,
    "prior": 0x21, "next": 0x22, "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27, "menu": 0x5D, **{f"f{n}": 0x6F + n for n in range(1, 25)}}
HELD = {0x10, 0x11, 0x12, 0x5B}
EXTENDED = {0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E, 0x5B, 0x5D}
LETTERS = {0x0D: 13, 0x08: 8, 0x09: 9, 0x1B: 27, 0x20: 32}  # keys that also write something
IN_FIELDS = {"ctrl+a": (0xB1, 0, -1), "ctrl+c": (0x301, 0, 0), "ctrl+v": (0x302, 0, 0), "ctrl+x": (0x300, 0, 0), "ctrl+z": (0x304, 0, 0)}  # messages of the classic text fields
BUTTONS = {"left": (0x201, 1, 0x02, 0x04), "right": (0x204, 2, 0x08, 0x10), "middle": (0x207, 0x10, 0x20, 0x40)}  # message of pressing it, its bit, for SendInput: down, up
SHELL = {"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd", "TaskListThumbnailWnd", "SynTrackCursorWindowClass", "NotifyIconOverflowWindow"}
DEAF = (("ApplicationFrameWindow", "the Store's toolkit"), ("WinUI", "WinUI"), ("HwndWrapper[", "WPF"))  # class -> what does not take messages


class _Class(c.Structure):
    _fields_ = [("style", w.UINT), ("proc", PTR), ("a", c.c_int), ("b", c.c_int), ("instance", PTR), ("icon", PTR), ("cursor", PTR), ("background", PTR),
                ("menu", w.LPCWSTR), ("name", w.LPCWSTR)]


class _Mouse(c.Structure):
    _fields_ = [("dx", w.LONG), ("dy", w.LONG), ("data", w.DWORD), ("flags", w.DWORD), ("time", w.DWORD), ("extra", SIZE)]


class _Key(c.Structure):
    _fields_ = [("key", w.WORD), ("scan", w.WORD), ("flags", w.DWORD), ("time", w.DWORD), ("extra", SIZE)]


class _Either(c.Union):
    _fields_ = [("mouse", _Mouse), ("key", _Key)]


class _Input(c.Structure):
    _fields_ = [("type", w.DWORD), ("u", _Either)]


class _LastInput(c.Structure):
    _fields_ = [("size", w.DWORD), ("time", w.DWORD)]


class _Bitmap(c.Structure):
    _fields_ = [("size", w.DWORD), ("width", w.LONG), ("height", w.LONG), ("planes", w.WORD), ("bits", w.WORD), ("compression", w.DWORD), ("image", w.DWORD),
                ("xp", w.LONG), ("yp", w.LONG), ("used", w.DWORD), ("important", w.DWORD), ("colors", w.DWORD * 3)]


class _Thread(c.Structure):
    _fields_ = [("size", w.DWORD), ("flags", w.DWORD), ("active", w.HWND), ("focus", w.HWND), ("capture", w.HWND), ("menu", w.HWND), ("move", w.HWND), ("caret", w.HWND), ("box", w.RECT)]


class _Process(c.Structure):
    _fields_ = [("size", w.DWORD), ("usage", w.DWORD), ("pid", w.DWORD), ("heap", SIZE), ("module", w.DWORD), ("threads", w.DWORD), ("parent", w.DWORD), ("priority", w.LONG),
                ("flags", w.DWORD), ("file", w.WCHAR * 260)]


def library(name: str, **functions):
    found = c.WinDLL(name, use_last_error=True)
    for function, (result, *arguments) in functions.items():
        f = getattr(found, function)
        f.restype, f.argtypes = result, arguments
    return found


ENUM = c.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
PROC = c.WINFUNCTYPE(LONG, w.HWND, w.UINT, SIZE, LONG)
_H, _I, _U, _B, _P = w.HWND, c.c_int, w.UINT, w.BOOL, c.POINTER
user = library(
    "user32", EnumWindows=(_B, ENUM, w.LPARAM), GetClassNameW=(_I, _H, w.LPWSTR, _I), GetWindowTextW=(_I, _H, w.LPWSTR, _I), IsWindow=(_B, _H), IsWindowVisible=(_B, _H),
    IsIconic=(_B, _H), GetWindowThreadProcessId=(w.DWORD, _H, _P(w.DWORD)), GetForegroundWindow=(_H,), SetForegroundWindow=(_B, _H), GetCursorPos=(_B, _P(w.POINT)),
    SetCursorPos=(_B, _I, _I), GetWindowRect=(_B, _H, _P(w.RECT)), ScreenToClient=(_B, _H, _P(w.POINT)), GetWindow=(_H, _H, _U), GetWindowLongPtrW=(LONG, _H, _I),
    SendMessageTimeoutW=(LONG, _H, _U, SIZE, LONG, _U, _U, _P(SIZE)), PostMessageW=(_B, _H, _U, SIZE, LONG), EnumChildWindows=(_B, _H, ENUM, w.LPARAM),
    ChildWindowFromPointEx=(_H, _H, w.POINT, _U), GetDC=(PTR, _H), ReleaseDC=(_I, _H, PTR), PrintWindow=(_B, _H, PTR, _U), SendInput=(_U, _U, _P(_Input), _I),
    MapVirtualKeyW=(_U, _U, _U), VkKeyScanW=(c.c_short, w.WCHAR), ShowWindow=(_B, _H, _I), ShowWindowAsync=(_B, _H, _I), SetWindowPos=(_B, _H, _H, _I, _I, _I, _I, _U),
    GetGUIThreadInfo=(_B, w.DWORD, _P(_Thread)), SystemParametersInfoW=(_B, _U, _U, PTR, _U), SetProcessDpiAwarenessContext=(_B, PTR), SetThreadDpiAwarenessContext=(PTR, PTR),
    GetWindowDpiAwarenessContext=(PTR, _H), GetAwarenessFromDpiAwarenessContext=(_I, PTR), PhysicalToLogicalPointForPerMonitorDPI=(_B, _H, _P(w.POINT)),
    SetLayeredWindowAttributes=(_B, _H, w.DWORD, w.BYTE, w.DWORD), DefWindowProcW=(LONG, _H, _U, SIZE, LONG), RegisterClassW=(w.ATOM, _P(_Class)), CreateWindowExW=(_H, w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD, _I, _I, _I, _I, _H, PTR, PTR, PTR),
    GetLastInputInfo=(_B, _P(_LastInput)), GetMessageW=(_B, _P(w.MSG), _H, _U, _U), DispatchMessageW=(LONG, _P(w.MSG)), NotifyWinEvent=(None, w.DWORD, _H, w.LONG, w.LONG))
gdi = library("gdi32", CreateCompatibleDC=(PTR, PTR), CreateCompatibleBitmap=(PTR, PTR, _I, _I), SelectObject=(PTR, PTR, PTR), DeleteObject=(_B, PTR), DeleteDC=(_B, PTR),
              GetDIBits=(_I, PTR, PTR, _U, _U, PTR, _P(_Bitmap), _U), SetStretchBltMode=(_I, PTR, _I),
              StretchBlt=(_B, PTR, _I, _I, _I, _I, PTR, _I, _I, _I, _I, w.DWORD))
kernel = library("kernel32", OpenProcess=(w.HANDLE, w.DWORD, _B, w.DWORD), CloseHandle=(_B, w.HANDLE), GetModuleHandleW=(PTR, w.LPCWSTR), GetTickCount=(w.DWORD,), CreateMutexW=(w.HANDLE, PTR, _B, w.LPCWSTR),
                 QueryFullProcessImageNameW=(_B, w.HANDLE, w.DWORD, w.LPWSTR, _P(w.DWORD)), WaitForSingleObject=(w.DWORD, w.HANDLE, w.DWORD), ReleaseMutex=(_B, w.HANDLE),
                 GetApplicationUserModelId=(w.LONG, w.HANDLE, _P(w.DWORD), w.LPWSTR), CreateToolhelp32Snapshot=(w.HANDLE, w.DWORD, w.DWORD),
                 Process32FirstW=(_B, w.HANDLE, _P(_Process)), Process32NextW=(_B, w.HANDLE, _P(_Process)))
dwm = library("dwmapi", DwmGetWindowAttribute=(w.LONG, _H, w.DWORD, PTR, w.DWORD))
shell = library("shell32", ShellExecuteW=(PTR, _H, w.LPCWSTR, w.LPCWSTR, w.LPCWSTR, w.LPCWSTR, _I))


class Pixels:
    """Two windows of one pixel that Chromium makes an exception for. They have a thread of their own: one that does not answer holds up others.

    `window` has the class of the taskbar's small pictures, and is off the screen. While it is shown, Chromium paints all its windows
    (native_window_occlusion_tracker_win.cc). `finger` has the class that touchpad drivers put under the pointer. Chromium drops the wheel
    if another program's window is at that place, but not for this one (mouse_wheel_util.cc)."""

    def __init__(self):
        self.window, self.finger, self._ready = None, None, threading.Event()
        threading.Thread(target=self._run, daemon=True).start()
        self._ready.wait(2)

    def _run(self) -> None:
        def handle(window, message, wide, long):
            if message == 0x8001:  # WM_APP + 1, from show()
                user.ShowWindow(window, 8 if wide else 0)  # without activating it
                return 0
            return user.DefWindowProcW(window, message, wide, long)

        proc, module = PROC(handle), kernel.GetModuleHandleW(None)
        for name in ("TaskListThumbnailWnd", "SynTrackCursorWindowClass"):
            user.RegisterClassW(byref(_Class(proc=c.cast(proc, PTR), instance=module, name=name)))
        self.window = user.CreateWindowExW(0x08000080, "TaskListThumbnailWnd", None, 0x80000000, -32000, -32000, 1, 1, None, None, module, None)
        self.finger = user.CreateWindowExW(0x08080088, "SynTrackCursorWindowClass", None, 0x80000000, 0, 0, 1, 1, None, None, module, None)
        user.SetLayeredWindowAttributes(self.finger, 0, 1, 2)  # nearly invisible
        self._ready.set()
        message = w.MSG()
        while user.GetMessageW(byref(message), None, 0, 0) > 0:
            user.DispatchMessageW(byref(message))

    def show(self, on: bool) -> None:
        user.PostMessageW(self.window, 0x8001, int(on), 0)
        if on:
            user.NotifyWinEvent(0x8002, self.window, 0, 0)  # "it is shown", again: Chrome forgets when the real ones have come and gone

    @contextmanager
    def under(self, x: int, y: int):
        """For the moments of turning the wheel"""
        user.SetWindowPos(self.finger, -1, x, y, 1, 1, 0x50)  # on top, shown, not activated
        try:
            yield
        finally:
            user.SetWindowPos(self.finger, -1, x, y, 1, 1, 0x90)


class Desktop(Sight):
    def __init__(self):
        super().__init__()
        user.SetProcessDpiAwarenessContext(PTR(-4 & (2 ** (8 * c.sizeof(PTR)) - 1)))  # each screen has its scale. First, or sizes are made up
        self.allowed = os.environ.get("MINICODER_COMPUTER_GUARD") == "1"  # may the guard be switched on, if this computer has it off?
        self._note = Path.home() / ".minicoder" / "foreground-guard"  # what it was, for the case that we die in between
        self._mutex = kernel.CreateMutexW(None, False, "Local\\PocketHarnessComputer")
        self._pixel: Pixels | None = None
        self._awake: dict[int, float] = {}  # window of Chromium -> when we last made it paint
        self._told: set[int] = set()  # windows that were told to be the active one
        self._owed = 0  # the user's window, while another one is active because it has a menu open after a takeover
        self._theirs = 0
        self._kept = None  # how it looked while the user's pointer was on it
        self._apps: dict[int, str] = {}  # process -> its name
        self._unprotect()

    # -- windows -----------------------------------------------------------------------

    def _kind(self, window: int) -> str:
        name = c.create_unicode_buffer(256)
        user.GetClassNameW(window, name, 256)
        return name.value

    def _pid(self, window: int) -> int:
        pid = w.DWORD()
        user.GetWindowThreadProcessId(window, byref(pid))
        return pid.value

    def _process(self, pid: int, ask):
        handle = kernel.OpenProcess(0x1000, False, pid)
        if not handle:
            return ""
        try:
            name, size = c.create_unicode_buffer(1024), w.DWORD(1024)
            return name.value if ask(handle, name, size) else ""
        finally:
            kernel.CloseHandle(handle)

    def _program(self, pid: int) -> str:
        if pid not in self._apps:
            path = self._process(pid, lambda handle, name, size: kernel.QueryFullProcessImageNameW(handle, 0, name, byref(size)))
            self._apps[pid] = path.replace("/", "\\").rsplit("\\", 1)[-1].removesuffix(".exe").removesuffix(".EXE") or "unknown"
        return self._apps[pid]

    def _store_id(self, pid: int) -> str:
        """What the start menu calls a program of the Store"""
        return self._process(pid, lambda handle, name, size: kernel.GetApplicationUserModelId(handle, byref(size), name) == 0)

    def _all(self, inside: int = 0) -> list[int]:
        """From the topmost to the lowest"""
        found = []
        keep = ENUM(lambda window, _: found.append(window) or True)
        user.EnumChildWindows(inside, keep, 0) if inside else user.EnumWindows(keep, 0)
        return found

    def _shown(self, window: int) -> bool:
        cloaked = w.DWORD()  # programs of the Store that sleep are "visible" too
        dwm.DwmGetWindowAttribute(window, 14, byref(cloaked), 4)
        return bool(user.IsWindowVisible(window)) and not cloaked.value

    def _box(self, window: int) -> tuple[int, int, int, int]:
        """On the screen, without the invisible border"""
        r = w.RECT()
        if dwm.DwmGetWindowAttribute(window, 9, byref(r), c.sizeof(r)) and not user.GetWindowRect(window, byref(r)):
            raise ComputerError("this window is gone. Use action=apps to see what is open")
        return r.left, r.top, r.right - r.left, r.bottom - r.top

    def _own(self, window: int, kind: str) -> tuple[int, str]:
        """(process, program). Windows of the Store all belong to one program, that only holds the real one."""
        pid = self._pid(window)
        if kind == "ApplicationFrameWindow":
            pid = next((p for h in self._all(window) if self._kind(h) == "Windows.UI.Core.CoreWindow" and (p := self._pid(h)) != pid), pid)
        return pid, self._program(pid)

    def _is_main(self, window: int, kind: str) -> bool:
        """One that the user would call a window, no menu and no hint"""
        style, extended, owner = user.GetWindowLongPtrW(window, -16), user.GetWindowLongPtrW(window, -20), user.GetWindow(window, 4)
        if kind in SHELL or kind == "Windows.UI.Core.CoreWindow" or extended & 0x80:
            return False
        return bool(style & 0xC00000 == 0xC00000 or extended & 0x40000 or (not owner and user.GetWindowTextW(window, c.create_unicode_buffer(4), 4)))

    def windows(self) -> list[Window]:
        """From the lowest to the topmost."""
        found = []
        for window in reversed(self._all()):
            kind = self._kind(window)
            if not self._shown(window) or not self._is_main(window, kind):
                continue
            title = c.create_unicode_buffer(1024)
            user.GetWindowTextW(window, title, 1024)
            pid, app = self._own(window, kind)
            hidden = bool(user.IsIconic(window))
            box = self._box(window)
            if hidden or (box[2] > 4 and box[3] > 4):
                found.append(Window(window, app, title.value, pid, box, hidden))
        return found

    def window(self, id: int) -> Window:
        found = next((one for one in self.windows() if one.id == id), None)
        if found is None:
            raise ComputerError(f"there is no window {id}. Use action=apps to see what is open")
        return found

    def _popups(self, window: Window) -> list[int]:
        """Its open menus and lists, from the lowest to the topmost"""
        pids, found = {window.pid, self._pid(window.id)}, []
        for one in reversed(self._all()):
            if one == window.id or self._pid(one) not in pids or not self._shown(one) or self._is_main(one, kind := self._kind(one)) or kind in SHELL:
                continue
            owner = user.GetWindow(one, 4)
            while owner and owner != window.id and (above := user.GetWindow(owner, 4)):
                owner = above
            if owner not in (None, 0, window.id):
                continue  # it belongs to another window of the program
            _, _, width, height = self._box(one)
            if width > 4 and height > 4:
                found.append(one)
        return found

    def of(self, window: Window, entry: dict) -> bool:
        return super().of(window, entry) or bool(entry.get("id")) and self._store_id(window.pid).lower() == entry["id"].lower()

    def runs(self, entry: dict) -> bool:
        """Is there a process of this program of the menu, also without a window?"""
        app = entry["app"].lower().removesuffix(".exe") + ".exe"
        return any(file.lower() == app or "!" in entry["id"] and self._store_id(pid).lower() == entry["id"].lower() for pid, _, file in self._processes())

    @staticmethod
    def _processes() -> list[tuple[int, int, str]]:
        """(process, the one that has started it, its file)"""
        one, found = _Process(size=c.sizeof(_Process)), []
        snapshot = kernel.CreateToolhelp32Snapshot(2, 0)
        more = kernel.Process32FirstW(snapshot, byref(one))
        while more:
            found.append((one.pid, one.parent, one.file))
            more = kernel.Process32NextW(snapshot, byref(one))
        kernel.CloseHandle(snapshot)
        return found

    def above(self, pid: int) -> list[int]:
        """The processes that have started this one, from the nearest on"""
        parents = {one: parent for one, parent, _ in self._processes()}
        found = []
        while (pid := parents.get(pid)) and pid not in found:
            found.append(pid)
        return found

    def active(self) -> int:
        return user.GetForegroundWindow() or 0

    def activate(self, window: int) -> None:
        user.SetForegroundWindow(window)
        if self.active() != window:
            time.sleep(0.02)
        if self.active() != window:  # the guard is meant for us too, unless we were the last to press a key. This one means nothing to anyone
            self._keys((0xE8, True), (0xE8, False))
            user.SetForegroundWindow(window)

    def give_back(self, window: int) -> None:
        """The user's window is the active one again, if another has taken that."""
        for _ in range(10):
            if not window or self.active() == window or not user.IsWindow(window):
                return
            self.activate(window)
            time.sleep(0.03)

    def show(self, window: Window) -> Window:
        """Get a minimized window to where it has pixels: behind the user's. And have Chromium paint, though it is covered."""
        if window.hidden:
            before = self.active()
            user.ShowWindowAsync(window.id, 4)  # without activating it
            end = time.monotonic() + 1.5
            while (shown := self.window(window.id)).hidden and time.monotonic() < end:
                time.sleep(0.05)
            if shown.hidden:
                raise ComputerError("this window is minimized and does not come back")
            if before:
                user.SetWindowPos(window.id, before, 0, 0, 0, 0, 0x13)
            self.give_back(before)
            time.sleep(0.2)  # it draws itself
            window = shown
        if self.toolkit(window) == "Chromium":
            self._pixel = self._pixel or Pixels()
            self._pixel.show(True)
            if window.id not in self._awake:
                time.sleep(0.35)  # its first picture after a while
            self._awake[window.id] = time.monotonic()
        return window

    def start(self, entry: dict) -> None:
        if (code := shell.ShellExecuteW(None, "open", f"shell:AppsFolder\\{entry['id']}", None, None, 4) or 0) <= 32:  # what Windows calls an error
            raise ComputerError(f"Windows could not start {entry['name']} (error {code})")

    def toolkit(self, window: Window) -> str:
        """"Chromium" (also Electron), "Qt", or "" for all others"""
        kind = self._kind(window.id)
        return "Chromium" if kind.startswith("Chrome_WidgetWin") else "Qt" if kind.startswith("Qt") else ""

    def ignores(self, window: Window) -> str | None:
        """The toolkit, if the program does not take messages."""
        kind = self._kind(window.id)
        return next((name for beginning, name in DEAF if kind.startswith(beginning)), None)

    # -- the guard of Windows against programs that come to the front --------------------

    def guard(self) -> int:
        value = w.DWORD()
        user.SystemParametersInfoW(0x2000, 0, byref(value), 0)
        return value.value

    def _set_guard(self, ms: int) -> bool:
        for _ in range(4):
            user.SystemParametersInfoW(0x2001, 0, PTR(ms), 0)  # the last 0: until the user signs out, nothing is saved
            if self.guard() == ms:
                return True
            self._keys((0xE8, True), (0xE8, False))  # while it is on, only the one who has pressed the last key may change it. This key means nothing
            time.sleep(0.02)
        return False

    def keeps_front(self) -> bool:
        """Will the user's window stay in front when we click?"""
        return self.allowed or self.guard() > 0

    def _protect(self) -> None:
        if self.allowed and not self.guard():
            self._note.parent.mkdir(parents=True, exist_ok=True)
            self._note.write_text("0")
            self._set_guard(GUARD)

    def _unprotect(self) -> None:
        """Some time after the last action, and not after each: it takes a key, see above, and that must not come in between the user's."""
        if not self._note.exists():
            return
        last, end = _LastInput(size=c.sizeof(_LastInput)), time.monotonic() + 1
        while user.GetLastInputInfo(byref(last)) and (kernel.GetTickCount() - last.time) & 0xFFFFFFFF < 500 and time.monotonic() < end:
            time.sleep(0.05)
        if self._set_guard(0):
            self._note.unlink(missing_ok=True)

    # -- pictures ----------------------------------------------------------------------

    def _raw(self, window: Window) -> list[tuple[tuple[int, int, int, int], bytes]]:
        if self._kept:
            kept, self._kept = self._kept, None
            return kept
        return [(self._box(one), self._pixels(one)) for one in (window.id, *self._popups(window))]

    def _pixels(self, window: int) -> bytes:
        r = w.RECT()
        user.GetWindowRect(window, byref(r))
        width, height = r.right - r.left, r.bottom - r.top
        if width <= 0 or height <= 0:
            raise ComputerError("the window cannot be photographed")
        screen = user.GetDC(None)
        dc, bitmap = gdi.CreateCompatibleDC(screen), gdi.CreateCompatibleBitmap(screen, width, height)
        try:
            before = gdi.SelectObject(dc, bitmap)
            good = user.PrintWindow(window, dc, 2)  # also what the graphics card has drawn
            gdi.SelectObject(dc, before)
            if (own := self._own_size(window)) != (width, height):  # it does not know about scales, and has drawn itself smaller
                large, small = gdi.CreateCompatibleDC(screen), gdi.SelectObject(dc, bitmap)
                stretched = gdi.CreateCompatibleBitmap(screen, width, height)
                last = gdi.SelectObject(large, stretched)
                gdi.SetStretchBltMode(large, 4)  # smooth
                gdi.StretchBlt(large, 0, 0, width, height, dc, 0, 0, *own, 0xCC0020)
                gdi.SelectObject(large, last)
                gdi.SelectObject(dc, small)
                gdi.DeleteDC(large)
                gdi.DeleteObject(bitmap)
                bitmap = stretched
            info, raw = _Bitmap(size=40, width=width, height=-height, planes=1, bits=32), c.create_string_buffer(width * height * 4)
            if not good or not gdi.GetDIBits(dc, bitmap, 0, height, raw, byref(info), 0):
                raise ComputerError("the window cannot be photographed")
        finally:
            gdi.DeleteObject(bitmap)
            gdi.DeleteDC(dc)
            user.ReleaseDC(None, screen)
        x, y, wide, high = self._box(window)
        left, top = x - r.left, y - r.top
        if (left, top, wide, high) == (0, 0, width, height):
            return raw.raw
        data = memoryview(raw)  # without the invisible border
        return b"".join(data[((top + row) * width + left) * 4:((top + row) * width + left + wide) * 4] for row in range(high))

    @staticmethod
    def _own_size(window: int) -> tuple[int, int]:
        """In the pixels that the window itself believes in"""
        r, before = w.RECT(), user.SetThreadDpiAwarenessContext(user.GetWindowDpiAwarenessContext(window))
        user.GetWindowRect(window, byref(r))
        user.SetThreadDpiAwarenessContext(before)
        return r.right - r.left, r.bottom - r.top

    # -- acting ------------------------------------------------------------------------

    @contextmanager
    def acting(self, window: Window, takeover: bool = False):
        """One action at a time, also with other conversations."""
        kernel.WaitForSingleObject(self._mutex, 60_000)
        try:
            self._protect()
            self.takeover, self.still = takeover, 0.2
            self._theirs = theirs = self._owed or self.active()
            pointer = self.where()
            if takeover:
                self._activate_for_real(window)
            elif self.active() != window.id:
                self._tell(window, True)
            first = self._look(window)
            try:
                yield
            finally:
                self.takeover = False
                self.settled(window, still=self.still, active=0 if takeover else theirs, first=first)
                if takeover:
                    self._kept = self._look(window)  # what opens under the pointer closes when it leaves
                    user.SetCursorPos(*pointer)
                self._owed = theirs if takeover and theirs != window.id and self._popups(window) else 0
                if not self._owed:
                    self.give_back(theirs)
        finally:
            kernel.ReleaseMutex(self._mutex)

    def _activate_for_real(self, window: Window) -> None:
        end = time.monotonic() + 1
        while self.active() != window.id and time.monotonic() < end:
            self.activate(window.id)
            time.sleep(0.03)
        if self.active() != window.id:
            raise ComputerError("the window does not come to the front, so the user's mouse and keyboard would go to another one")
        time.sleep(0.05)

    def _tell(self, window: Window, active: bool) -> None:
        """Make a window believe that it is the active one, or that this is over. Others than these do not need it."""
        if self.toolkit(window):
            for message, wide in ((0x86, int(active)), (0x06, int(active)), (0x07 if active else 0x08, 0)):  # WM_NCACTIVATE, WM_ACTIVATE, WM_SETFOCUS or WM_KILLFOCUS
                self._send(window.id, message, wide, 0)
            (self._told.add if active else self._told.discard)(window.id)

    def _steady(self, window: Window) -> None:
        """Before we type: without the guard a click may have brought the window to the front. Then the user's comes back, and ours is told again."""
        if not self.takeover and self._theirs != window.id and self.active() != self._theirs:
            time.sleep(0.03)
            self.give_back(self._theirs)
            self._tell(window, True)

    def where(self) -> tuple[int, int]:
        """The user's pointer."""
        p = w.POINT()
        user.GetCursorPos(byref(p))
        return p.x, p.y

    def _send(self, window: int, message: int, wide: int, long: int) -> None:
        """And wait until it is done, but not for a window that hangs, or that has opened a dialog in answer"""
        done = SIZE()
        if not user.SendMessageTimeoutW(window, message, wide, long, 3, 1500, byref(done)):
            self._refused()

    def _post(self, window: int, message: int, wide: int, long: int) -> None:
        if not user.PostMessageW(window, message, wide, long):
            self._refused()

    @staticmethod
    def _refused() -> None:
        if c.get_last_error() == 5:
            raise ComputerError("this program runs as administrator, and Windows lets no other program operate it. The user has to do that")

    def _way(self, window: Window):
        """Chromium takes sent messages in the right order. For others they are posted, like real ones, since a menu or dialog that opens would hold us up."""
        return self._send if self.toolkit(window) == "Chromium" else self._post

    def _under(self, window: Window, x: int, y: int) -> int:
        """The window that gets a click there: an open menu, or the innermost one."""
        def has(one: int) -> bool:
            left, top, width, height = self._box(one)
            return left <= x < left + width and top <= y < top + height

        found = next((one for one in (*reversed(self._popups(window)), window.id) if has(one)), None)
        if found is None:
            raise ComputerError("this place is outside of the window. Coordinates go from 0 to 1000 across and down its last picture")
        if self._kind(found).startswith(("Chrome_WidgetWin", "Qt")):
            return found
        while True:
            p = w.POINT(x, y)
            user.ScreenToClient(found, byref(p))
            inner = user.ChildWindowFromPointEx(found, p, 7)  # not what is hidden, off or transparent
            if not inner or inner == found:
                return found
            found = inner

    @staticmethod
    def _inside(window: int, x: int, y: int) -> int:
        """A place on the screen, as messages name it: from the window's corner, and in its own pixels if it does not know about scales"""
        p, context = w.POINT(x, y), user.GetWindowDpiAwarenessContext(window)
        if user.GetAwarenessFromDpiAwarenessContext(context) < 2:
            user.PhysicalToLogicalPointForPerMonitorDPI(window, byref(p))
            before = user.SetThreadDpiAwarenessContext(context)
            user.ScreenToClient(window, byref(p))
            user.SetThreadDpiAwarenessContext(before)
        else:
            user.ScreenToClient(window, byref(p))
        return _pair(p.x, p.y)

    def click(self, window: Window, x: int, y: int, button: str = "left", count: int = 1) -> None:
        self.clicked = x, y
        message, bit, down, up = BUTTONS[button]
        if self.takeover:
            user.SetCursorPos(x, y)
            time.sleep(0.03)
            for _ in range(count):
                self._buttons(down)
                time.sleep(0.02)
                self._buttons(up)
                time.sleep(0.03)
            return
        under, way = self._under(window, x, y), self._way(window)
        place = self._inside(under, x, y)
        way(under, 0x200, 0, place)
        for n in range(count):
            way(under, message + 2 if n == 1 else message, bit, place)  # the second one is a message of its own
            time.sleep(0.015)
            way(under, message + 1, 0, place)
            time.sleep(0.015)

    def hover(self, window: Window, x: int, y: int) -> None:
        if not self.takeover:
            raise ComputerError("on Windows a menu that opens under the pointer needs the user's real one: takeover=true. Often a click opens it too")
        self.clicked = x, y
        user.SetCursorPos(x, y)
        self._buttons(0x01)  # it has moved
        time.sleep(0.3)

    def scroll(self, window: Window, x: int, y: int, direction: str, steps: int) -> None:
        sideways, turn = direction in ("left", "right"), 120 if direction in ("up", "right") else -120
        if self.takeover:
            user.SetCursorPos(x, y)
            for _ in range(steps):
                self._buttons(0x1000 if sideways else 0x800, turn)
                time.sleep(0.02)
        else:
            under, way = self._under(window, x, y), self._way(window)
            with self._pixel.under(x, y) if way == self._send else nullcontext():
                for _ in range(steps):
                    way(under, 0x20E if sideways else 0x20A, (turn & 0xFFFF) << 16, _pair(x, y))
                    time.sleep(0.015)

    def drag(self, window: Window, start: tuple[int, int], end: tuple[int, int]) -> None:
        self.clicked = start
        points = [tuple(round(a + (b - a) * step / 20) for a, b in zip(start, end)) for step in range(1, 21)]
        if self.takeover:
            user.SetCursorPos(*start)
            self._buttons(0x02)
            for point in points:
                time.sleep(0.03)
                user.SetCursorPos(*point)
                self._buttons(0x01)
            time.sleep(0.3)
            self._buttons(0x04)
            return
        under, way = self._under(window, *start), self._way(window)
        way(under, 0x200, 0, self._inside(under, *start))
        way(under, 0x201, 1, self._inside(under, *start))
        for point in points:
            time.sleep(0.012)
            way(under, 0x200, 1, self._inside(under, *point))
        time.sleep(0.03)
        way(under, 0x202, 0, self._inside(under, *end))

    @staticmethod
    def _buttons(flags: int, data: int = 0) -> None:
        one = _Input(0, _Either(mouse=_Mouse(0, 0, data & 0xFFFFFFFF, flags, 0, 0)))
        user.SendInput(1, byref(one), c.sizeof(_Input))

    @staticmethod
    def _keys(*keys: tuple[int, bool]) -> None:
        """Real ones: (key, is it going down?)"""
        many = (_Input * len(keys))(*(_Input(1, _Either(key=_Key(k, user.MapVirtualKeyW(k, 0), (0 if down else 2) | (k in EXTENDED), 0, 0))) for k, down in keys))
        user.SendInput(len(keys), many, c.sizeof(_Input))

    def _field(self, window: Window) -> int:
        """Who gets the letters: the window itself, or in classic programs the part of it that has the focus"""
        if self.toolkit(window):
            return window.id
        info = _Thread(size=c.sizeof(_Thread))
        user.GetGUIThreadInfo(user.GetWindowThreadProcessId(window.id, None), byref(info))
        if info.focus:
            return info.focus
        return self._under(window, *self.clicked) if self.clicked else window.id

    def key(self, window: Window, chord: str) -> None:
        """ctrl+s, Return, F5"""
        *held, last = [k.strip().lower() for k in chord.split("+")] if chord.strip("+") else [chord]
        codes = [KEYS.get(name, 0) for name in held]
        if not all(code in HELD for code in codes):
            raise ComputerError(f"{chord!r}: the keys to hold are ctrl, alt, shift and win")
        code = KEYS.get(last, 0)
        if not code and len(last) == 1 and (found := user.VkKeyScanW(last)) != -1:
            code = found & 0xFF
            codes += [0x10] if found & 0x100 and 0x10 not in codes else []  # it takes shift
        if not code:
            raise ComputerError(f"there is no key {last!r}. Names are like ctrl+s, Return, F5, pagedown; for text use action=type")
        if self.takeover:
            self._keys(*((k, True) for k in (*codes, code)), *((k, False) for k in (code, *reversed(codes))))
            return
        self._steady(window)
        field, name = self._field(window), "+".join([*held, last])
        if name in IN_FIELDS and "edit" in self._kind(field).lower():
            self._post(field, *IN_FIELDS[name])
        elif name == "alt+f4":
            self._post(window.id, 0x10, 0, 0)
        elif held:
            raise ComputerError(f"Windows does not pass {name} on to a program in the background. Use its button or menu, or takeover=true. To replace what a field holds, "
                                "action=type with ref or x,y does that already")
        elif len(last) == 1:
            self.write(window, last)
        else:
            self._press(self._way(window), field, code)

    @staticmethod
    def _press(way, field: int, code: int) -> None:
        long = 1 | user.MapVirtualKeyW(code, 0) << 16 | (code in EXTENDED) << 24
        way(field, 0x100, code, long)
        if way.__name__ == "_send" and code in LETTERS:  # for posted keys the program makes this one itself
            way(field, 0x102, LETTERS[code], long)
        way(field, 0x101, code, long | 0xC0000000)

    def write(self, window: Window, text: str, instead: bool = False) -> None:
        """Any character, whatever the keyboard and the input method are. instead: of all that the field holds."""
        text = text.replace("\r\n", "\n")
        self.still = 0.35  # it comes letter by letter, after the click into the field
        if self.takeover:
            if instead:
                self.key(window, "ctrl+a")
            for unit in _units(text):
                if unit == 10:
                    self._keys((0x0D, True), (0x0D, False))
                else:
                    both = (_Input * 2)(*(_Input(1, _Either(key=_Key(0, unit, flags, 0, 0))) for flags in (4, 6)))
                    user.SendInput(2, both, c.sizeof(_Input))
                time.sleep(0.004)
            return
        self._steady(window)
        field, way = self._field(window), self._way(window)
        if instead and "edit" in self._kind(field).lower():
            self._post(field, *IN_FIELDS["ctrl+a"])
        elif instead and self.clicked:
            self.click(window, *self.clicked, count=3)  # all of the line, or of the paragraph. For more there is uia.Elements.mark()
            time.sleep(0.08)
        for unit in _units(text):
            if unit in (9, 10):
                self._press(way, field, 0x0D if unit == 10 else 0x09)
            elif way == self._send:
                way(field, 0x100, 0xE7, 1)  # VK_PACKET: a character that is on no key
                way(field, 0x102, unit, 1)
                way(field, 0x101, 0xE7, 0xC0000001)
            else:
                way(field, 0x102, unit, 1)
                time.sleep(0.002)

    def rest(self) -> None:
        """The model is thinking, which can take a minute. The user gets their keyboard back if a menu still has it. But our windows go on
        believing that they are active: a menu closes when that ends."""
        self.give_back(self._owed)
        self._owed = 0
        self._unprotect()

    def park(self) -> None:
        """At the end nothing of ours is left on the desktop."""
        self.rest()
        for one in self.windows():
            if one.id in self._told and one.id != self.active():
                self._tell(one, False)
        self._told.clear()
        self._awake.clear()
        if self._pixel:
            self._pixel.show(False)


def _pair(x: int, y: int) -> int:
    return (y & 0xFFFF) << 16 | x & 0xFFFF


def _units(text: str) -> tuple[int, ...]:
    raw = text.encode("utf-16-le", "surrogatepass")
    return struct.unpack(f"<{len(raw) // 2}H", raw)
