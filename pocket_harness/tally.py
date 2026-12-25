"""What a turn has taken, counted by the program and not told by the model.

It goes to the window with the end of the turn (turn_finished, `spent`), for the line below the answer. The export
has a table of its own (export.py), from what is kept with each message.

How long each service takes to its first word stays on this computer, for the menu of models:

    ~/.minicoder/speed.json    {"host model": [[seconds since 1970, ms], ...]}
"""

import statistics
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .limits import read_json, write_json

FILE = Path.home() / ".minicoder" / "speed.json"
SAMPLES, TOO_OLD = 20, 7 * 86400  # the latest ones, of the last week: a service has better and worse days


@dataclass
class Tally:
    steps: int = 0  # replies of the model
    calls: int = 0
    model_ms: int = 0
    tools_ms: int = 0  # of all calls together, also if they ran at the same time
    reviews: int = 0
    blocked: int = 0
    firsts: list = field(default_factory=list)  # (which model of which service, ms to its first word)

    def step(self, spent: dict, key: str) -> None:
        self.steps += 1
        self.model_ms += spent["ms"]
        if "first_ms" in spent:
            self.firsts.append((key, spent["first_ms"]))

    def call(self, took: dict) -> None:
        self.calls += 1
        self.tools_ms += took.get("ms", 0)
        if review := took.get("review"):
            self.reviews += 1
            self.blocked += review["decision"] == "block"

    def report(self, before: dict, after: dict) -> dict:
        """before, after: the tokens of the conversation, Agent._totals(). So sub-agents and reviews are in it."""
        tokens = {k: max(0, after[k] - (before[k] or 0)) for k in after if after[k] is not None}
        return {**{k: v for k, v in asdict(self).items() if k != "firsts"}, **tokens}


def remember(firsts: list) -> None:
    if firsts:
        known, now = read_json(FILE), int(time.time())
        for key, ms in firsts:
            before = known.get(key)
            known[key] = [*(before if isinstance(before, list) else []), [now, ms]][-SAMPLES:]
        write_json(FILE, known)


def recall(key: str, known: dict) -> dict | None:
    """How long it usually takes to its first word, and when that was last seen. known: the file"""
    try:
        recent = [(at, ms) for at, ms in known.get(key) or () if time.time() - at < TOO_OLD]
        return {"ms": round(statistics.median(ms for _, ms in recent)), "at": recent[-1][0]} if recent else None
    except (TypeError, ValueError):
        return None
