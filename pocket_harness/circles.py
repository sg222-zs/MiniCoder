"""Does a turn still get anywhere? Nothing else would stop a model that repeats itself: every single call may succeed.

- The same call that fails the same way again and again: the model is told to try another way.
- Steps that neither change anything nor show anything new: the model is told after 12, 24 and 48 of them, and decides.
  Only after 60 the turn is stopped, for that costs money and nobody may be watching.
"""

import hashlib
import json
import re
from collections import Counter
from pathlib import Path

from .events import tool_status
from .permissions import Permission

SAME_FAILURES = 3  # after so many the model is told to try something else
# A step that has taken WAITED seconds counts a quarter: to look now and then whether a build is ready is no circle
CIRCLE, CIRCLE_END, WAITED = 12, 60, 10
_TIMES = re.compile(r"\d+(\.\d+)?\s*(ms|s|sec|seconds?)\b|\d+:\d\d(:\d\d)?")  # "3 failed in 0.21s" is the same result as in 0.24s


class Circles:
    def __init__(self, may_change):
        self.may_change = may_change  # (call) -> may it change something?
        self.advanced = False  # has the turn brought anything new since the goal was last checked?
        self.begin_turn()

    def begin_turn(self) -> None:
        self.failures: Counter = Counter()  # (tool, arguments) -> how often in a row
        self.bad_commands: Counter = Counter()  # whatever was changed in between
        self.known: set = set()  # calls and results so far
        self.stale = 0.0  # steps in a row that brought no news
        self.told = 0  # how often the model has heard of these

    def user_spoke(self) -> None:
        """The way may be another one now: what came before does not count."""
        self.failures.clear()
        self.stale = self.told = 0

    def refused(self, tc) -> None:
        self.failures[call_key(tc)] += 1

    def ended(self, tc, status: str) -> None:
        """A call that ran, in the model's order."""
        if status != "ok":
            self.failures[call_key(tc)] += 1
            if tc.name == "bash":
                self.bad_commands[tc.arguments.get("command")] += 1
        elif tc.name in Permission.CHANGES_NOTHING:
            self.failures.pop(call_key(tc), None)
        else:
            self.failures.clear()  # something has changed, so what failed before may work now

    def repeated(self, tool_calls) -> list[str]:
        """What to tell the model about calls that will not work the next time either."""
        said = []
        for key, tc in {call_key(tc): tc for tc in tool_calls}.items():
            if self.failures[key] >= SAME_FAILURES:
                del self.failures[key]
                said.append(f"This same call of {tc.name} has failed {SAME_FAILURES} times, and nothing was changed in between. "
                            "Do not repeat it: read the error again and try another way, or tell the user what is in the way.")
        return said

    def brings_news(self, tool_calls, results) -> bool:
        """Has a step shown or changed anything that the turn did not have before?"""
        news = False
        for tc, result in zip(tool_calls, results):
            pictures = {_picture(a["path"]) for a in getattr(result, "attachments", None) or () if a.get("kind") == "image"}
            # read_file says no more than the name of a picture: the same one under another name is nothing new
            found = pictures if pictures and tc.name == "read_file" else {_TIMES.sub("", result), *pictures}
            if tool_status(tc.name, result) == "ok" and self.may_change(tc):
                found.add(call_key(tc))  # many a change says nothing: mkdir, git add
            news = news or not found <= self.known
            self.known |= found
        self.advanced = self.advanced or news
        return news

    def look(self, tool_calls, results, waited: bool = False) -> tuple[bool, str | None]:
        """After each step: has the turn to end, and what the model has to hear. waited: the step has taken a while."""
        if self.brings_news(tool_calls, results):
            self.stale = self.told = 0
            return False, None
        if waited and any(tc.name == "wait" for tc in tool_calls):
            return False, None  # it does what it should: nothing is new yet
        self.stale += 0.25 if waited else 1
        if self.stale >= CIRCLE_END:
            return True, None
        if self.stale < CIRCLE * 2 ** self.told:
            return False, None
        self.told += 1
        return False, ("Your latest steps neither changed anything nor showed anything new. If you are waiting for something, "
                       "wait longer in one call. Otherwise try another way, or finish and tell the user what is open.")


def _picture(path: str) -> str:
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        return path


def call_key(tc) -> tuple[str, str]:
    return tc.name, json.dumps(tc.arguments, sort_keys=True, default=str)
