"""The process that has the desktop, see helper.py: nothing else imports this, since x11.py and win32.py each work on one system only."""

import base64
import hashlib
import json
import os
import queue
import sys
import threading
import time
import zlib
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

from . import ComputerError
from .elements import FIELDS, PLAIN
from .helper import find_program
from .pictures import around, cut, enlarged, news, png, replaced, ring

if WINDOWS := sys.platform == "win32":
    from .uia import Elements
    from .win32 import Desktop
else:
    from .elements import Elements
    from .x11 import Desktop

IDLE = 40  # seconds without an action, then see rest()
FORGET = 600  # and then park(): the conversation is over, or left alone
APPEARS = 2.5  # seconds for an element to be there that is called by its name
LARGE = 1_400_000  # pixels of a window: models get larger pictures made smaller, so what has changed is also shown enlarged
OPENING, STARTING = 12, 45  # seconds for a program to show its window, and as long as it is seen to run


class Computer:
    """The methods. x and y go from 0 to 1000 across and down the last picture of the window: models find a place much
    better that way than in pixels (tried with deepseek-v4.1-flash: off by some 10 pixels, not by 100)."""

    def __init__(self):
        self.desktop = Desktop()
        self._elements = None
        self._pool = ThreadPoolExecutor(1)
        self._shown: dict[int, tuple[int, int, bytes, bytes]] = {}  # window -> its last picture: width, height, a hash, and itself, packed
        self._warned: set[int] = set()  # windows where the last action was held back, see _outdated()
        self._said: dict[str, tuple[str, str]] = {}  # ref -> role and name, as the model knows it
        self._listed: dict[int, list[tuple]] = {}  # window -> (ref, (role, name)) of what it named the last time
        self._views: dict[int, tuple[int, int, int, int]] = {}  # window -> what its last picture showed, from the window's corner

    @property
    def elements(self):
        if self._elements is None:
            self._elements = Elements()
        return self._elements

    def windows(self) -> dict:
        return {"windows": [w._asdict() for w in self.desktop.windows()], "active": self.desktop.active()}

    def above(self, pid: int) -> list[int]:
        """For Windows: the processes that have started this one"""
        return self.desktop.above(pid)

    def look(self, window: int, x: int | None = None, y: int | None = None, to_x: int | None = None, to_y: int | None = None, only: bool = False) -> dict:
        """x, y: this place also enlarged. only: just the picture, of the part from there to to_x, to_y or of all of it, with every pixel."""
        self.desktop.clicked = None
        if only:
            target = self.desktop.show(self.desktop.window(window))
            pixels, (_, _, width, height) = self.desktop.picture(target)
            x, y, to_x, to_y = (min(max(edge, 0), 1000) for edge in ((x, y, to_x, to_y) if None not in (x, y, to_x, to_y) else (0, 0, 1000, 1000)))
            left, right, top, bottom = min(x, to_x) * width // 1000, max(x, to_x) * width // 1000, min(y, to_y) * height // 1000, max(y, to_y) * height // 1000
            if right - left < 8 or bottom - top < 8:
                raise ComputerError("this part is too small: x, y is one corner and to_x, to_y the other, from 0 to 1000")
            return {"window": target._asdict(), "size": [right - left, bottom - top],
                    "png": base64.b64encode(png(cut(pixels, width, (left, top, right - left, bottom - top)), right - left, bottom - top)).decode()}
        return self._seen(self.desktop.show(self.desktop.window(window)), self.desktop.windows(), (x, y) if x is not None and y is not None else None)

    def _seen(self, window, before, closer=None, brief=False) -> dict:
        """What there is to see now. before: the windows there were, to tell which have opened. closer: a place to show enlarged.
        Without it that is done with the place of a click that missed, and with what an action has changed.
        brief: no picture of the whole window if it looks as before: the model has that. (Only what has changed, if that is little, was tried:
        the model then looked at the whole window again, and a request costs more than a picture.)"""
        now = self.desktop.windows()
        window = next((w for w in now if w.id == window.id), window)
        new = [w._asdict() for w in now if w.id not in {b.id for b in before}]
        if window not in now:
            return {"window": window._asdict(), "closed": True, "new": new, "elements": []}
        if window.hidden:  # the user has put it away in the meantime: there would be nothing but its title
            window = self.desktop.show(window)
        reading = self._names(window)
        pixels, (left, top, width, height) = self.desktop.picture(window)
        old, now_shown = self._shown.get(window.id), (width, height, hashlib.blake2b(pixels).digest())
        same, part = old is not None and old[:3] == now_shown, None
        if closer:
            part = around(min(max(closer[0], 0), 1000) * width // 1000, min(max(closer[1], 0), 1000) * height // 1000, width, height)
        elif old and not same and old[:2] == (width, height) and width * height > LARGE:
            part = news(zlib.decompress(old[3]), pixels, width, height)
        if not same:
            self._shown[window.id] = *now_shown, zlib.compress(pixels, 1)
        if self.desktop.clicked:
            place = self.desktop.clicked[0] - left, self.desktop.clicked[1] - top
            ring(pixels, width, height, *place)
            part = around(*place, width, height) if same else part
        near = {} if part is None else {
            "near": base64.b64encode(enlarged(pixels, width, part)).decode(),
            "near_at": [round(part[0] * 1000 / width), round((part[0] + part[2]) * 1000 / width), round(part[1] * 1000 / height), round((part[1] + part[3]) * 1000 / height)]}
        self._views[window.id] = left - window.box[0], top - window.box[1], width, height
        self._same_refs(window.id, elements := reading())
        for e in elements:
            x, y, w, h = e.pop("box")
            e["at"] = [round((x + w / 2 - left) * 1000 / width), round((y + h / 2 - top) * 1000 / height)]
            self._said[e["ref"]] = e["role"], e["name"]
        return {"window": window._asdict(), "closed": False, "jumps": not self.desktop.keeps_front(), "same": same, "size": [width, height], "new": new, "elements": elements,
                **({} if brief and same else {"png": base64.b64encode(png(pixels, width, height)).decode()}), **near}

    def _same_refs(self, window: int, elements: list[dict]) -> None:
        """Many pages make all their elements anew when one of them changes. What has the role and name of one that is gone, both the only ones,
        gets its ref: so it need not be told again, and what the model remembers stays true."""
        before, now = self._listed.get(window, []), {e["ref"] for e in elements}
        said = Counter((e["role"], e["name"]) for e in elements)
        gone = {what: ref for ref, what in before if ref not in now and [w for _, w in before].count(what) == 1}
        for e in elements:
            what = e["role"], e["name"]
            if e["name"] and said[what] == 1 and what in gone and e["ref"] not in {ref for ref, _ in before}:
                self.elements.rename(e["ref"], gone[what])
                e["ref"] = gone[what]
        self._listed[window] = [(e["ref"], (e["role"], e["name"])) for e in elements]

    def _names(self, window):
        """A function that gives the elements. On Windows they are read while we see to the picture: most of that time is the program's."""
        def look() -> list[dict]:
            try:
                return self.elements.look(window)
            except OSError:
                return []  # no library for it

        return self._pool.submit(look).result if WINDOWS else look

    def _point(self, window, x, y) -> tuple[int, int]:
        if window.id not in self._views:
            raise ComputerError("x and y are places in the picture of the window, and there is none yet: action=look")
        if not (0 <= x <= 1000 and 0 <= y <= 1000):
            raise ComputerError("x and y go from 0 to 1000 across and down the window")
        left, top, width, height = self._views[window.id]
        return window.box[0] + left + min(round(x * width / 1000), width - 1), window.box[1] + top + min(round(y * height / 1000), height - 1)

    def read(self, window: int) -> dict:
        """All that the window says, also what is scrolled out of sight. No picture."""
        target = self.desktop.window(window)
        try:
            found = self.elements.look(target, everything=True)
        except OSError:
            found = []
        for e in found:
            e.pop("box")
            self._said[e["ref"]] = e["role"], e["name"]
        return {"window": target._asdict(), "elements": found}

    def _there(self, window, ref: str | None) -> str | None:
        """The ref, or that of what has taken its place: pages make their elements anew, and then the old one is nowhere. Only if there
        is one with this role and name, and no other."""
        node = self.elements.find(ref) if ref else None
        if node is None or ref not in self._said or self.elements.box(node):
            return ref
        same = [e["ref"] for e in self.elements.look(window) if (e["role"], e["name"]) == self._said[ref] and e["name"]]
        return same[0] if len(same) == 1 else ref

    def _place(self, window, ref) -> tuple[int, int] | None:
        """The middle of an element. None if it is not in sight."""
        node = self.elements.find(ref)
        if node is None:
            raise ComputerError(f"there is no element {ref}. Refs come from action=look")
        box = self.elements.box(node)
        if box is None:
            return None
        x, y = box[0] + box[2] // 2, box[1] + box[3] // 2
        _, _, width, height = self.desktop.window(window.id).box
        inside = window.box[0] <= x < window.box[0] + width and window.box[1] <= y < window.box[1] + height
        return (x, y) if inside or self.desktop._popups(window) else None

    def _called(self, window, name: str, field: bool = False) -> str:
        """The ref of the element with this name. It may take a moment until it is there: a menu that opens, the next page.
        field: to type into. Many have no name of their own, only a label to the left of them or above."""
        end, wanted = time.monotonic() + APPEARS, " ".join(name.split()).casefold()
        while True:
            found = self.elements.look(window)
            for e in found:
                self._said[e["ref"]] = e["role"], e["name"]
            named = [(" ".join((e["name"] or e["text"]).split()).casefold(), e) for e in found if e["box"]]
            for exact, fits in ((True, lambda said: said == wanted), (False, lambda said: said.startswith(wanted)), (False, lambda said: wanted in said)):
                hits = [e for said, e in named if fits(said)]
                if field and hits:
                    fields = [e for e in found if e["box"] and e["role"] in FIELDS]
                    hits = [e for e in hits if e in fields] or [min(near, key=lambda f: _apart(hits[0]["box"], f["box"])) for near in [
                        [f for f in fields if _apart(hits[0]["box"], f["box"]) < 400]] if near]
                hits = [e for e in hits if e["role"] not in PLAIN and e["role"] not in ("heading", "paragraph")] or hits
                if len(hits) == 1:
                    return hits[0]["ref"]
                if hits:
                    # by their numbers alone the model could not tell them apart, and clicked at a place that it had guessed
                    which = ", ".join(f"{e['ref']} {e['role']}{'' if exact else ' ' + repr(_short(e['name'] or e['text']))}{self._at(window, e['box'])}" for e in hits[:8])
                    more = f" and {len(hits) - 8} more" if len(hits) > 8 else ""
                    what = f"{len(hits)} elements are called {name!r}" if exact else f"nothing is called just {name!r}, and {len(hits)} elements have it in their name"
                    raise ComputerError(f"{what}: {which}{more}. Give the ref, or x and y")
            if not found:
                raise ComputerError("this program does not name what is in its window: give x and y")
            if time.monotonic() >= end:
                raise ComputerError(f"no field in sight is called {name!r}, or has such a label" if field else f"nothing in sight is called {name!r}")
            time.sleep(0.1)

    def _at(self, window, box) -> str:
        """Where in the picture its middle is, from 0 to 1000."""
        left, top, width, height = self._views.get(window.id) or (0, 0, *window.box[2:])
        if not width or not height:
            return ""
        x, y = box[0] + box[2] / 2 - window.box[0] - left, box[1] + box[3] / 2 - window.box[1] - top
        return f" at {round(x * 1000 / width)},{round(y * 1000 / height)}"

    def _texts(self, window) -> dict[str, None]:
        """What the window says now. In its order, each once."""
        try:
            return {said: None for e in self.elements.look(window) if (said := (e["name"] or e["text"]).strip())}
        except OSError:
            return {}

    def act(self, window: int, wait: int = 0, **step) -> dict:
        d = self.desktop
        before = d.windows()
        target = d.show(d.window(window))
        if self._outdated(target, step):
            return {**self._seen(target, before), "outdated": True}
        self._do(target, **step)
        waited = {"waited": self._changes(target, wait)} if wait else {}
        return {**self._seen(target, before, brief=True), **waited}

    def steps(self, window: int, steps: list[dict], takeover: bool = False) -> dict:
        """Several actions, all planned from the last picture, and one picture at the end. It stops when that plan cannot hold any more: something
        failed, or a window has opened or closed. Tells how far it got, which steps nothing was to be seen of, and what the window said in between
        that is gone at the end: that something was not saved, for one."""
        d = self.desktop
        before = d.windows()
        target, known, done, unseen, why = d.show(d.window(window)), {w.id for w in before}, 0, [], ""
        if self._outdated(target, steps[0]):
            return {**self._seen(target, before), "outdated": True}
        known_texts, passing = self._texts(target) if len(steps) > 1 else {}, {}
        for step in steps:
            wait = step.pop("wait", 0)
            try:
                if step["action"] == "wait":
                    if not self._wait(target, **{k: v for k, v in step.items() if k != "action"}) and (step.get("ref") or step.get("text")):
                        raise ComputerError("what the step waits for has not happened")
                else:
                    self._do(target, **step, takeover=takeover)
                    if not d.changed:
                        unseen.append(done + 1)
                    if wait:
                        self._changes(target, wait)
            except ComputerError as e:
                why = str(e)
                break
            done += 1
            if {w.id for w in d.windows()} != known:
                why = "a window has opened or closed"
                break
            if known_texts and done < len(steps) and step["action"] != "wait":
                texts = self._texts(target)
                passing |= {said: done for said in texts if said not in known_texts and said not in passing}
                known_texts |= texts
        seen = self._seen(target, before, brief=True)
        last = {(e["name"] or e["text"]).strip() for e in seen["elements"]}
        return {**seen, "passing": [[n, said[:200]] for said, n in passing.items() if said not in last][:12], "done": done, "of": len(steps), "unseen": unseen, "why": why if done < len(steps) else ""}

    def _outdated(self, window, step: dict) -> bool:
        """Has the place that the model points at changed since the picture it knows? The user had a look at the window, and with that a menu has
        closed: the click would go to what is behind it. Only once in a row, or what always moves, like a video, could never be clicked."""
        old, d = self._shown.get(window.id), self.desktop
        if step.get("x") is None or step.get("ref") or not old or window.id in self._warned:
            self._warned.discard(window.id)
            return False
        x, y = self._point(window, step["x"], step["y"])
        pixels, (left, top, width, height) = d.picture(window)
        if old[:2] == (width, height) and not replaced(zlib.decompress(old[3]), pixels, width, height, x - left, y - top):
            return False
        d.clicked = None
        self._warned.add(window.id)
        return True

    def _do(self, target, action: str, ref=None, name="", field="", x=None, y=None, to_x=None, to_y=None, text="", button="left", count=1, direction="down",
            takeover=False, submit=False) -> None:
        d = self.desktop
        d.clicked, ref = None, self._called(target, name or field, bool(field)) if name or field else self._there(target, ref)
        if WINDOWS and action == "click" and not (ref or takeover) and button == "left" and count == 1 and d.ignores(target):
            ref = self.elements.at(*self._point(target, x, y), "press")  # it takes no click there, but what is at this place can be pressed by name
        # what works by name needs no event at all
        quiet = ref is not None and not takeover and (action == "click" and button == "left" and count == 1 or action == "type") and not self._by_events(target)
        if not quiet and not (WINDOWS and action == "scroll"):
            self._takes_events(target, takeover)
        with d.acting(target, takeover):
            if action == "click":
                self._click(target, ref, x, y, button, count, quiet)
            elif action == "type":
                self._type(target, ref, x, y, text)
                if submit:
                    self._takes_events(target, takeover)
                    d.key(target, "Return")
            elif action == "key":
                for chord in text.split():
                    d.key(target, chord)
            elif action == "scroll":
                place = self._place(target, ref) if ref else self._point(target, x, y) if x is not None else None
                left, top, width, height = target.box
                place = place or (left + width // 2, top + height // 2)
                if takeover or not d.ignores(target) or not ((ref := self.elements.at(*place, "scroll")) and self.elements.scroll(ref, direction, count)):
                    d.scroll(target, *place, direction, count)
            elif action == "hover":
                d.hover(target, *(self._place(target, ref) if ref else self._point(target, x, y)) or (0, 0))
            elif action == "drag":
                start = self._place(target, ref) if ref else self._point(target, x, y)
                if start is None:
                    raise ComputerError(f"{ref} is not in sight: scroll to it first")
                d.drag(target, start, self._point(target, to_x, to_y))

    def _by_events(self, window) -> bool:
        """On Linux Chrome takes sent events in the background, and pages know what to do with a real click: many menus open only then. On
        Windows it was tried by name, and works."""
        return not WINDOWS and self.desktop.toolkit(window) == "Chromium"

    def _takes_events(self, window, takeover: bool) -> None:
        if not takeover and (toolkit := self.desktop.ignores(window)):
            raise ComputerError(f"This window of {window.app} is made with {toolkit}, which only takes the real mouse and keyboard. "
                                "Click and type on its refs, which works in the background, or use takeover=true")

    def _click(self, window, ref, x, y, button, count, quiet) -> None:
        d = self.desktop
        if ref is None:
            d.click(window, *self._point(window, x, y), button, count)
            return
        place = self._place(window, ref)
        if quiet and self.elements.press(ref):
            d.clicked = place
            return
        self._takes_events(window, d.takeover)
        if place is None:
            raise ComputerError(f"{ref} is not in sight: scroll to it first")
        d.click(window, *place, button, count)

    def _type(self, window, ref, x, y, text) -> None:
        """With a place: into the field there, instead of what it holds."""
        d = self.desktop
        if ref is None and x is None:
            d.write(window, text)
            return
        if WINDOWS and ref is None and not d.takeover:
            ref = self.elements.at(*self._point(window, x, y), "type")
        typed = d.toolkit(window) and d.keeps_front() if WINDOWS else self._by_events(window)  # then letters are better: pages notice them, not always what is filled in by name
        if ref is not None and not d.takeover and self.elements.find(ref) and not typed and self.elements.fill(ref, text):
            return
        self._click(window, ref, x, y, "left", 1, False)
        time.sleep(0.05)
        d.write(window, text, instead=not (ref and not d.takeover and self.elements.mark(ref)))

    def wait(self, window: int, count: int = 15, ref: str | None = None, text: str = "") -> dict:
        """Until the window has changed and is still again, for an answer that comes bit by bit. Or see _until()."""
        d = self.desktop
        d.clicked = None
        before, target = d.windows(), d.show(d.window(window))
        return {"waited": self._wait(target, count, ref, text), **self._seen(target, before, brief=True)}

    def _wait(self, window, count: int, ref: str | None = None, text: str = "") -> bool:
        return self._until(window, count, ref, text) if ref or text else self._changes(window, count)

    def _until(self, window, most: int, ref: str | None, text: str) -> bool:
        """Until this text is somewhere in the window, or this element is gone, like the button that stops an answer: something always
        moves while a program works, and it also pauses, so that it is still does not say that it is done."""
        if ref and ref not in self._said:
            raise ComputerError(f"there is no element {ref}. Refs come from action=look")
        end, wanted = time.monotonic() + most, text.casefold()
        while True:
            began = time.monotonic()
            found = self.elements.look(window, everything=True)
            if not found:
                if window.id not in {w.id for w in self.desktop.windows()}:
                    return True  # it has closed, and that is told anyway
                raise ComputerError("this program does not name what is in its window: wait without ref and text")
            there = any(wanted in e["name"].casefold() or wanted in e["text"].casefold() for e in found) if text else not any(
                e["ref"] == ref and (e["role"], e["name"]) == self._said[ref] for e in found)
            now = time.monotonic()
            if there:
                self.desktop.settled(window, still=0.4, most=2)
                return True
            if now >= end:
                return False
            time.sleep(min(max(0.7, 3 * (now - began)), max(end - now, 0)))  # at most a quarter of its time goes into our questions

    def _changes(self, window, most: int) -> bool:
        return self.desktop.settled(window, still=1.5, most=most, after_change=True)

    def open(self, name: str) -> dict:
        """A program of the menu: its window, if it has one, or it is started, behind what the user has in front."""
        entry = find_program(name)
        d = self.desktop
        d.clicked = None
        before, active = d.windows(), d.active()
        if there := [w for w in before if d.of(w, entry)]:
            return {**self._seen(d.show(there[-1]), before), "was_open": True}
        known, began, new, runs = {w.id for w in before}, time.monotonic(), [], True
        d.start(entry)
        while not new and (passed := time.monotonic() - began) < STARTING and runs:
            time.sleep(0.02 if passed < 2 else 0.2)
            new = [w for w in d.windows() if w.id not in known]
            if not new and passed >= OPENING:  # a large one takes longer after a while. In vain only if it has ended
                runs = d.runs(entry)
        if not new and runs:
            raise ComputerError(f"{entry['name']} runs, but has shown no window in {STARTING} seconds. It may still be busy with its start, or be only a "
                                "symbol in the taskbar. Look again with action=apps, there is no need to start it in another way")
        if not new:
            raise ComputerError(f"{entry['name']} was started, but after {OPENING} seconds there is neither a window nor a process of it. action=apps shows what is open")
        d.give_back(active)
        d.loaded(new[-1], most=10, active=active)
        new = [w for w in d.windows() if w.id not in known] or new
        return self._seen(new[-1], before) | {"new": [w._asdict() for w in new[:-1]]}


def _short(name: str) -> str:
    name = " ".join(name.split())
    return name if len(name) <= 60 else name[:59] + "…"


def _apart(label: tuple[int, int, int, int], field: tuple[int, int, int, int]) -> float:
    """How far a field is from its label: to the right in the same row, or below it. Elsewhere it belongs to another one."""
    x, y, wide, high = label
    left, top, _, tall = field
    if top < y + high and y < top + tall and left >= x:
        return left - x - wide
    return top - y - high + 20 if 0 <= top - y - high < 60 and left < x + max(wide, 60) else 1e6


def serve() -> None:
    answers = os.fdopen(os.dup(1), "w", encoding="utf-8")
    os.dup2(2, 1)  # a library that prints must not end up in the answers
    computer, lines = None, queue.Queue()

    def read() -> None:
        for line in sys.stdin:
            lines.put(line)
        lines.put("")

    threading.Thread(target=read, daemon=True).start()
    while True:
        idle, line = 0, None
        while line is None:
            try:
                line = lines.get(timeout=IDLE)
            except queue.Empty:
                idle += IDLE
                if computer is not None:
                    computer.desktop.rest() if idle < FORGET else computer.desktop.park()
        if not line:
            break
        request = json.loads(line)
        try:
            computer = computer or Computer()
            answer = {"result": getattr(computer, request.pop("method"))(**request)}
        except ComputerError as e:
            answer = {"error": str(e)}
        except Exception as e:  # noqa: BLE001 -- the answer has to come, whatever it is
            answer = {"error": f"{type(e).__name__}: {e}. This is a fault of the tool. What you asked for may have been done all the same: "
                               "see with action=look before you do it again"}
        print(json.dumps(answer), file=answers, flush=True)
    if computer is not None:
        computer.desktop.park()
