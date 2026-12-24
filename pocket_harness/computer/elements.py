"""What is in a window, by name: AT-SPI, what screen readers use, through the library that comes with GTK desktops.

It says where a button is more exactly than a picture, and can press it and fill fields without any pointer. Not
every program tells: games show nothing here, nor do Chrome and Electron unless we have started them (x11.py, start), and
then the picture has to do.
"""

import ctypes as c
import time
from ctypes import c_char_p, c_int, c_void_p

MAX, TIME = 600, 4.0  # elements and seconds for a look. What the model gets of them is up to tools/computer.py
MAX_ALL, TIME_ALL = 3000, 10.0  # and for all there is, also what is scrolled out of sight
CHECKED, EDITABLE, ENABLED, EXPANDED, FOCUSED, PRESSED, SELECTED, SENSITIVE, SHOWING = 4, 7, 8, 10, 12, 20, 23, 24, 25
SAID = {CHECKED: "checked", EXPANDED: "expanded", FOCUSED: "focused", PRESSED: "pressed", SELECTED: "selected"}
# they hold others, and say nothing themselves
LAYOUT = frozenset({"panel", "filler", "scroll pane", "viewport", "split pane", "root pane", "layered pane", "separator", "section", "redundant object",
                    "scroll bar", "grouping", "application", "frame", "window", "unknown", "invalid", "internal frame", "menu bar", "tool bar", "page tab list"})
TEXTS = frozenset({"text", "entry", "password text", "terminal", "paragraph", "document text", "spin button", "editbar", "document frame"})
SCROLLS = frozenset({"scroll pane", "viewport", "document web", "document frame", "list box", "table", "tree table", "tree"})
FIELDS = frozenset({"entry", "password text", "spin button", "editbar", "edit", "combo box", "document text", "terminal"})  # to type into, on both systems
PLAIN = frozenset({"static", "label", "text", "image", "icon"})  # nothing to act on


def tidy(found: list[dict]) -> list[dict]:
    """Without what says the same again: a page tells of a link, and then of the text and the picture in it. That is half of its lines."""
    kept: list[dict] = []
    for e in found:
        said = e["name"] or e["text"]
        x, y = (e["box"] or (0, 0))[:2]
        # what a whole page is called says nothing about the text in it
        if e["role"] in PLAIN and "focused" not in e["states"] and said and any(
                said in (above["name"], above["text"]) or said in above["name"] for above in kept[-4:] if above["box"] and e["box"] and "document" not in above["role"]
                and -2 <= x - above["box"][0] < above["box"][2] and -2 <= y - above["box"][1] < above["box"][3]):  # it may be cut off there
            continue
        kept.append(e)
    return kept


class _Box(c.Structure):
    _fields_ = [(n, c_int) for n in ("x", "y", "width", "height")]


class Elements:
    """Raises OSError if the library is not there."""

    def __init__(self):
        self.a = c.CDLL("libatspi.so.0")
        self.glib = c.CDLL("libglib-2.0.so.0")
        self.glib.g_free.argtypes = [c_void_p]
        for name, result, *arguments in (
            ("init", c_int), ("get_desktop", c_void_p, c_int), ("set_timeout", None, c_int, c_int),
            ("accessible_get_child_count", c_int, c_void_p, c_void_p), ("accessible_get_child_at_index", c_void_p, c_void_p, c_int, c_void_p),
            ("accessible_get_name", c_void_p, c_void_p, c_void_p), ("accessible_get_role_name", c_void_p, c_void_p, c_void_p),
            ("accessible_get_process_id", c.c_uint, c_void_p, c_void_p), ("accessible_get_state_set", c_void_p, c_void_p),
            ("state_set_contains", c_int, c_void_p, c_int), ("accessible_get_component_iface", c_void_p, c_void_p),
            ("component_get_extents", c.POINTER(_Box), c_void_p, c_int, c_void_p), ("accessible_get_action_iface", c_void_p, c_void_p),
            ("action_get_n_actions", c_int, c_void_p, c_void_p), ("action_do_action", c_int, c_void_p, c_int, c_void_p),
            ("accessible_get_text_iface", c_void_p, c_void_p), ("text_get_character_count", c_int, c_void_p, c_void_p),
            ("text_get_text", c_void_p, c_void_p, c_int, c_int, c_void_p), ("accessible_get_editable_text_iface", c_void_p, c_void_p),
            ("editable_text_set_text_contents", c_int, c_void_p, c_char_p, c_void_p),
        ):
            function = getattr(self.a, "atspi_" + name)
            function.restype, function.argtypes = result, arguments
        self.a.atspi_init()
        self.a.atspi_set_timeout(800, 3000)  # a program that hangs must not hang us
        self._refs: dict[str, tuple[int, str]] = {}  # ref -> (element, its role)
        self._names: dict[int, str] = {}

    def _text(self, pointer) -> str:
        if not pointer:
            return ""
        try:
            return c.string_at(pointer).decode("utf-8", "replace")
        finally:
            self.glib.g_free(pointer)

    def _children(self, node):
        for i in range(max(0, min(self.a.atspi_accessible_get_child_count(node, None), 2000))):
            if child := self.a.atspi_accessible_get_child_at_index(node, i, None):
                yield child

    def _has(self, node, *states) -> list[bool]:
        found = self.a.atspi_accessible_get_state_set(node)
        return [bool(found and self.a.atspi_state_set_contains(found, s)) for s in states]

    def name(self, node) -> str:
        return self._text(self.a.atspi_accessible_get_name(node, None))

    def box(self, node) -> tuple[int, int, int, int] | None:
        """On the screen."""
        component = self.a.atspi_accessible_get_component_iface(node)
        found = component and self.a.atspi_component_get_extents(component, 0, None)
        if not found:
            return None
        b = (found.contents.x, found.contents.y, found.contents.width, found.contents.height)
        self.glib.g_free(c.cast(found, c_void_p))
        return b if b[2] > 0 and b[3] > 0 else None

    def content(self, node, limit: int = 300) -> str:
        text = self.a.atspi_accessible_get_text_iface(node)
        if not text:
            return ""
        size = self.a.atspi_text_get_character_count(text, None)
        said = self._text(self.a.atspi_text_get_text(text, 0, min(max(size, 0), limit), None))
        return said + ("..." if size > limit else "")

    def look(self, window, everything: bool = False) -> list[dict]:
        """[{"ref", "role", "name", "text", "states", "box"}] of what the window shows. Empty if the program does not tell.
        everything: also what is scrolled out of sight, whose box may be None."""
        began, found = time.monotonic(), []
        most, seconds, length = (MAX_ALL, TIME_ALL, 5000) if everything else (MAX, TIME, 300)
        apps = [app for app in self._children(self.a.atspi_get_desktop(0)) if self.a.atspi_accessible_get_process_id(app, None) == window.pid]
        tops = [w for app in apps for w in self._children(app)]
        # one program can have several windows. Menus are windows without a name
        named = [w for w in tops if self.name(w) in (window.title, "")] or tops

        def walk(node, depth, scrolled=False):
            if depth > 60 or len(found) >= most or time.monotonic() - began > seconds:
                return
            showing, enabled, sensitive, editable = self._has(node, SHOWING, ENABLED, SENSITIVE, EDITABLE)
            if not showing and depth and not (everything and scrolled):  # elsewhere it is hidden, like a menu that is closed
                return
            role, name = self._text(self.a.atspi_accessible_get_role_name(node, None)), self.name(node)
            scrolled = scrolled or role in SCROLLS
            said = self.content(node, length) if role in TEXTS or (role == "label" and not name) else ""
            if role not in LAYOUT and (name or said or editable):
                box = self.box(node)
                if box is not None or everything:
                    states = [word for state, word in SAID.items() if self._has(node, state)[0]] + ([] if enabled or sensitive else ["disabled"])
                    found.append({"ref": self._ref(node, role), "role": role, "name": name, "text": said if said != name else "", "states": states, "box": box})
            for child in self._children(node):
                walk(child, depth + 1, scrolled)

        for one in named:
            walk(one, 0)
        return tidy(found)

    def _ref(self, node: int, role: str) -> str:
        """The same element keeps its ref."""
        if node not in self._names:
            self._names[node] = ref = f"e{len(self._names) + 1}"
            self._refs[ref] = (node, role)
        return self._names[node]

    def rename(self, ref: str, old: str) -> None:
        """The element gets the ref of one that is gone."""
        self._refs[old] = self._refs.pop(ref)
        self._names[self._refs[old][0]] = old

    def find(self, ref: str) -> int | None:
        return self._refs.get(ref, (None, ""))[0]

    def press(self, ref: str) -> bool:
        """Without any pointer. False if it has nothing to press: a field's action would be Enter."""
        node, role = self._refs[ref]
        action = None if role in TEXTS else self.a.atspi_accessible_get_action_iface(node)
        return bool(action and self.a.atspi_action_get_n_actions(action, None) > 0 and self.a.atspi_action_do_action(action, 0, None))

    def mark(self, ref: str) -> bool:
        return False  # ctrl+a does it

    def fill(self, ref: str, text: str) -> bool:
        """Replace what a field holds. True only if it holds the text afterwards."""
        node, _ = self._refs[ref]
        if not self._has(node, EDITABLE)[0]:
            return False
        field = self.a.atspi_accessible_get_editable_text_iface(node)
        if not field or not self.a.atspi_editable_text_set_text_contents(field, text.encode(), None):
            return False
        time.sleep(0.05)
        return self.content(node, len(text) + 10) == text
