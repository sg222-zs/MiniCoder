"""The programs on the user's desktop, for the tool `computer` (tools/computer.py).

    x11.py       Linux: windows, pictures of them, mouse and keyboard for them
    elements.py  Linux: what is in a window, by name: buttons, fields, texts
    win32.py     Windows: the same as x11.py
    uia.py       Windows: the same as elements.py
    pictures.py  what both do with pictures
    server.py    a process of its own that has two of the above
    helper.py    the way to it, and the programs of the menu

Linux with X11, and Windows from 10 on. Nothing has to be installed: ctypes and the libraries of the desktop.
"""

import os
import sys
from ctypes.util import find_library


class ComputerError(Exception):
    """Something did not work. The text is for the model."""


def problem() -> str | None:
    """Why the desktop cannot be used here, or None."""
    if sys.platform == "win32":
        return None if sys.getwindowsversion().build >= 15063 else "operating desktop programs needs Windows 10 from 2017 or later"
    if not sys.platform.startswith("linux"):
        return "operating desktop programs works on Linux and Windows only"
    if os.environ.get("WAYLAND_DISPLAY") or os.environ.get("XDG_SESSION_TYPE") == "wayland":
        return "operating desktop programs needs an X11 session, and this one is Wayland"
    if not os.environ.get("DISPLAY"):
        return "there is no desktop here"
    missing = [name for name in ("X11", "Xtst", "Xi", "Xcomposite") if find_library(name) is None]
    return f"operating desktop programs needs these libraries: {', '.join('lib' + m for m in missing)}" if missing else None
