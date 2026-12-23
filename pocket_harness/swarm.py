"""/swarm: a few sub-agents at the same time, who talk to each other on one board.

After Antigravity's /swarm. The user starts it, never the model by itself. The main agent
is the coordinator: it splits the work and calls the tool `agent` with `tasks`, as for any
team (tools/agent.py). What is different from a team:

- Those that change files work at the same time, too, in the same folder. For each it is said
  which files are its own, and the edit tools refuse those of another one. Only a command can
  still touch them, so the parts should not depend on each other's half-done work.
- They have a tool `board`. What they post is there for all; @name also wakes that member,
  @all everybody. Between two steps a member hears what was meant for it.
- A member that has reported sleeps. That costs nothing: there is no request until somebody
  calls it. When all sleep and nobody was called, the swarm is over.
- One called `verifier` starts when the others are done, reads what they have changed and
  runs the tests. It calls whoever has to mend something, and looks again after that.

The user sees the board and each member beside the conversation, and can write on it.
Nothing is merged or committed: there is one folder, and the turn can be undone as a whole.
"""

import concurrent.futures
import fnmatch
import os
import re
import threading
from pathlib import Path
from typing import ClassVar

from .attachments import ToolResult
from .context import shorten
from .notes import note
from .permissions import FILE_WRITERS
from .tools.base import Tool

VERIFIER = "verifier"
MAX_WAKES = 6  # of one member, so that two of them cannot thank each other for ever
MAX_CHECKS = 3  # rounds of the verifier
TOKENS = 4_000_000  # of all members, those from the cache included. $MINICODER_SWARM_TOKENS
LONGEST_POST = 2000  # characters
_FILES = re.compile(r"\s*[*`]*(?:Files|文件)[*`]*\s*[:：][*`]*[ \t]*(.*)", re.IGNORECASE)
_MENTION = re.compile(r"(?<![\w@])@([\w-]+)")

PROMPT = """The user has started a swarm: you are its coordinator. Split the work quickly: nobody works while you think. Look only at what tells \
you where the parts are, not at how to solve them, then call `agent` once with `tasks`, 2 to 4 members, more only for clearly separate parts. \
In this turn they all run at the same time, and share a message board.
- `name`: one short word, they call each other by it (@name).
- `task`: a few lines. Its member has not seen this conversation, but can read: say what is wanted, in the words of the user where they matter, and \
where the specification and the code are. Do not list the mistakes or explain the solution, that is the member's work and would be done twice. \
Only what they share is agreed beforehand: names, signatures, formats.
- Each `task` begins with a line `Files: src/api/, tests/test_api.py`: the files, folders or patterns that only this member may edit. No two may \
have the same. What several would have to edit, give to one of them, or do it yourself before. For one that only reads: `Files: none`.
- Each member proves its own part. Only if the parts have to fit together, add a member named `verifier`. It starts when the others are done, \
and its `task` says which checks show that the whole works.
When they are done, tell the user what was done and what is open. \
If the work does not split into independent parts, say so in a sentence and do it yourself."""

# at the end of the result, for in the note above it was not heeded: up to 30 calls went over everything again
NEXT = ("Each member has checked its own part. Do not read or test the parts again: run at most one command that shows that the whole works, "
        "then answer the user. Only if that fails, look closer.")
NEXT_OPEN = "Not all have finished. Do what is missing yourself, without going over the rest again, and tell the user."

MEMBER = """You are {name}, a member of a swarm: several agents work at the same time in the same folder, each on its part.
{others}
Your own files: {files}. Do not edit those of others, also not with a command: ask them on the board. Leave alone what is half done elsewhere, \
a failing test of another part is not yours.
With `board` you post to all of them. @name wakes one, @all all. Post only what another one needs: a finding that changes their work, a \
question, an agreement. No greetings or progress. Your last message is posted as your report, so keep it under 100 words: what you did, how you checked it, what is open. After it you sleep until somebody calls you."""

CHECKER = """You are {name}, who checks whether the parts of a swarm's work fit together. The others have finished:
{others}
Each has checked its own part, and their reports are below: do not go through all of it again. Run the tests of the whole, look at the places where \
one part uses another, and do what your task asks. Edit nothing. If something is wrong, end with a message that names who has to mend it, as @name, \
with the exact error. They will do it, and you will be called again. If all is well, say in a few lines what you have checked, without any @name."""


class Board:
    """What the members say to each other, and who sleeps. Every method may be called from any thread."""

    def __init__(self, names: list[str], events=None, check=None):
        self.names = names
        self.posts: list[tuple[str, str]] = []
        self._events, self._check = events, check or (lambda: None)
        self._state = dict.fromkeys(names, "new")  # new, working, asleep or gone
        self._unread: dict[str, list[str]] = {n: [] for n in names}
        self._wakes = dict.fromkeys(names, 0)
        self._reported: set[str] = set()
        self._checked = 0  # how many posts of the others the verifier has seen
        self._over = False
        self._changed = threading.Condition()

    def post(self, author: str, text: str) -> list[str]:
        """Returns who was called. From the user, without a name in it, it is for all."""
        text = shorten(text.strip(), LONGEST_POST, "")
        with self._changed:
            called = {m.lower() for m in _MENTION.findall(text)}
            everybody = "all" in called or (author == "user" and not called & {n.lower() for n in self.names})
            to = [n for n in self.names if n != author and self._state[n] != "gone" and (everybody or n.lower() in called)]
            self.posts.append((author, text))
            for name in to:
                self._unread[name].append(f"{'The user' if author == 'user' else '@' + author}: {text}")
            self._changed.notify_all()
        if self._events is not None:
            self._events.emit("board_post", name=author, text=text)
        return to

    def news(self, name: str) -> str:
        """What was meant for this member since it last looked."""
        with self._changed:
            found, self._unread[name] = self._unread[name], []
        return "\n\n".join(found)

    def since(self, count: int) -> str:
        return "\n\n".join(f"@{author}: {text}" for author, text in self.posts[count:])

    def begin(self, name: str, after: list[str]) -> bool:
        """Sleep until those have reported whose results it needs, the verifier until all have. False: it is over before."""
        return self._sleep(name, "new", lambda: self._may_check() if name == VERIFIER else self._reported.issuperset(after))

    def sleep(self, name: str) -> bool:
        """It has reported. True: it is called again. False: all is done."""
        return self._sleep(name, "asleep", lambda: self._may_check() if name == VERIFIER else self._called(name))

    def leave(self, name: str) -> None:
        """It will not come back, whatever happens."""
        with self._changed:
            self._state[name] = "gone"
            self._reported.add(name)
            self._changed.notify_all()

    def end(self) -> None:
        with self._changed:
            self._over = True
            self._changed.notify_all()

    def _sleep(self, name: str, how: str, ready) -> bool:
        with self._changed:
            self._state[name] = how
            if how == "asleep":
                self._reported.add(name)
            self._changed.notify_all()
            while not ready():
                if self._over or self._finished():
                    return False
                self._changed.wait(0.2)
                self._check()  # raises when the user has stopped the turn
            self._state[name] = "working"
            self._wakes[name] += 1
            if name == VERIFIER:
                self._checked = self._by_others()
            return True

    # -- all of these with the lock --

    def _called(self, name: str) -> bool:
        return bool(self._unread[name]) and self._wakes[name] <= MAX_WAKES  # its start was one, too

    def _busy(self) -> bool:
        return any(self._state[n] in ("new", "working") or (self._state[n] == "asleep" and self._called(n))
                   for n in self.names if n != VERIFIER)

    def _by_others(self) -> int:
        return sum(author != VERIFIER for author, _ in self.posts)

    def _may_check(self) -> bool:
        return not self._busy() and self._by_others() > self._checked and self._wakes[VERIFIER] < MAX_CHECKS

    def _finished(self) -> bool:
        return not self._busy() and (self._state.get(VERIFIER, "gone") == "gone" or (self._state[VERIFIER] != "working" and not self._may_check()))


class BoardTool(Tool):
    name = "board"
    description = "Post a message to the board of the swarm, for all its members. @name in it wakes that member, @all everybody. Returns what was posted since you last used it."
    parameters: ClassVar[dict] = {
        "type": "object",
        "properties": {"text": {"type": "string", "description": "The message. Empty: only read what is new"}},
    }

    def __init__(self, board: Board, name: str):
        self._board, self._name, self._seen = board, name, 0

    def execute(self, text: str = "") -> str:
        fresh, self._seen = self._board.since(self._seen), len(self._board.posts)
        if text.strip():
            called = self._board.post(self._name, text)
            self._seen += 1
            fresh = f"Posted{', called ' + ', '.join('@' + c for c in called) if called else ''}." + (f"\n\nNew before it:\n{fresh}" if fresh else "")
        return ToolResult(fresh or "Nothing new.", status="ok")


def owner(path: str, work: list[dict]) -> str | None:
    """Whose file it is, by the `files` of the members: a file, a folder, or a pattern like src/*.py.
    Relative to the project, as for the edit tools, and not to where a command has gone with cd."""
    def full(name: str) -> Path:
        return Path(os.path.abspath(os.path.expanduser(name)))

    where = full(path)
    best, length = None, -1  # the most exact one: tests/api.py goes before tests/
    for item in work:
        for named in item["files"]:
            place = full(named)
            if len(str(place)) > length and (where == place or place in where.parents or fnmatch.fnmatchcase(str(where), str(place))):
                best, length = item["name"], len(str(place))
    return best


def prepare(work: list[dict]) -> None:
    """Names that can be called, and lists of files. Raises ValueError with a text for the model.
    The files stand in the text of the task: a field that the description of the tool does not have, models leave out."""
    for item in work:
        said = _FILES.match(item["task"])
        named = [f.strip(" `'\";；。").removesuffix(" .") for f in re.split(r"[,，、]", re.sub(r"[(（].*?[)）]", "", said[1]))] if said else []
        item["files"] = [f for f in named if f and f.lower() not in ("none", "无")]
        if not said and item["name"].lower() != VERIFIER and item["mode"] != "research":
            raise ValueError(f"the task of {item['name']} must begin with a line `Files: ` and what only this member may edit, or `Files: none`")
    renamed = {item["name"]: re.sub(r"[^\w-]+", "-", item["name"]).strip("-") or f"agent-{i}" for i, item in enumerate(work, 1)}
    taken: dict[str, str] = {}
    for item in work:
        item["name"] = renamed[item["name"]]
        if item["name"].lower() == VERIFIER:
            item["name"] = VERIFIER
        item["depends_on"] = [renamed.get(d, d) for d in item["depends_on"]] if isinstance(item["depends_on"], list) else item["depends_on"]
        if item["name"].lower() in ("all", "user"):
            raise ValueError(f"a member cannot be called {item['name']!r}")
        for file in item["files"]:
            if (key := os.path.normpath(file)) in taken:
                raise ValueError(f"{file} belongs to {taken[key]} and {item['name']}. Give it to one of them")
            taken[key] = item["name"]
    if all(item["name"] == VERIFIER for item in work):
        raise ValueError("a swarm needs members besides the verifier")
    if len({item["name"].lower() for item in work}) < len(work):
        raise ValueError("two members have the same name")


def run(tool, work: list[dict], cwd: str | None) -> ToolResult:
    """The whole swarm, on threads of its own. tool: the AgentTool, which makes the members."""
    agent = tool._parent_agent
    limit = int(os.getenv("MINICODER_SWARM_TOKENS") or TOKENS)
    before = _spent(agent)
    board = tool.board = Board([item["name"] for item in work], agent.events, agent.check_interrupt)
    if agent.events is not None:
        agent.events.emit("board_opened", members=[{"name": i["name"], "files": i["files"]} for i in work])

    def used_up() -> bool:
        return _spent(agent) - before > limit

    def guard(name: str):
        def refuse(tc) -> str | None:
            if used_up():
                return "The swarm has used the tokens it may use. Call no more tools: report what is done and what is open."
            path = tc.arguments.get("file_path")
            if tc.name in FILE_WRITERS and isinstance(path, str) and (whose := owner(path, work)) not in (None, name):
                return f"This file belongs to @{whose}. Tell them on the board what has to change in it, and go on with your own part."
            return None
        return refuse

    def member(item: dict) -> tuple[str, str]:
        name, checks = item["name"], item["name"] == VERIFIER
        try:
            if not board.begin(name, item["depends_on"]):
                return "It has not started: the swarm was over before.", "skipped"
            others = "\n".join(f"- @{i['name']}: {_about(i['task'])} (files: {', '.join(i['files']) or 'none'})"
                               for i in work if i is not item)
            about = CHECKER.format(name=name, others=others) if checks else MEMBER.format(
                name=name, others=f"The others:\n{others}" if others else "", files=", ".join(item["files"]) or "none in particular")
            # what it checks with is the main model, also where another one carries the work out
            worker = tool.worker(item, cwd, tools=[] if checks else [BoardTool(board, name)], without=FILE_WRITERS if checks else (), main_model=checks)
            worker.agent.messages.append(note("swarm", about))
            worker.agent.guard, worker.agent.news = guard(name), lambda: board.news(name)
            text = item["task"]
            if checks or item["depends_on"]:
                text += f"\n\nThe board so far:\n{board.since(0)}"
            try:
                while True:
                    seen = len(board.posts)
                    report, ended = worker.do(text)
                    board.post(name, report if ended == "done" else f"I have stopped before the end ({ended}).\n{report}")
                    if used_up() or ended == "error":
                        break
                    worker.waiting(True)
                    if not board.sleep(name):
                        break
                    worker.waiting(False)
                    text = f"New on the board:\n{board.since(seen)}\n\nCheck again." if checks else f"You were called on the board:\n{board.news(name)}"
                worker.finished(ended, report)
                return report, ended
            finally:
                worker.finished("interrupted", "")  # nothing, if it was said already
        finally:
            board.leave(name)

    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=len(work)) as pool:
            try:
                with agent.starting_threads():
                    futures = [pool.submit(member, item) for item in work]
                pending = set(futures)
                while pending:
                    done, pending = concurrent.futures.wait(pending, timeout=0.2, return_when=concurrent.futures.FIRST_COMPLETED)
                    for future in done:
                        future.result()  # raises when the turn was interrupted
                    agent._checkpoint()
            finally:
                board.end()  # the pool waits also for those that sleep
    finally:
        tool.board = None
    results = [f.result() for f in futures]
    reports = "\n\n".join(f"### {i['name']}\n{'' if how == 'done' else f'[did not finish: {how}]' + chr(10)}{shorten(text, 4000, '')}" for i, (text, how) in zip(work, results))
    said = shorten("\n\n".join(f"@{a}: {shorten(t, 400, '')}" for a, t in board.posts), 6000, "")
    fine = all(how == "done" for _, how in results)
    return ToolResult(f"[Swarm finished: {len(work)} members, {_spent(agent) - before:,} tokens]\n\n{reports}\n\n## The board\n{said}\n\n{NEXT if fine else NEXT_OPEN}",
                      status="ok" if fine else "error")


def _about(task: str) -> str:
    """Its first line that says something, for the others."""
    return next((line.strip() for line in task.splitlines() if line.strip() and not _FILES.match(line)), "")[:200]


def _spent(agent) -> int:
    total = 0
    for llm in agent._models():
        counts = getattr(llm, "usage_by_purpose", {}).get("sub-agents", {})
        total += counts.get("prompt", 0) + counts.get("completion", 0)
    return total
