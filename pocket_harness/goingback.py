"""Going back in a conversation: undo of a turn, back to an earlier message, and on after the program has stopped.

These are methods of Agent, which names them in its class."""

import contextlib
import json
from pathlib import Path

from . import checkpoints, constraints
from .attachments import tool_message, typed_text
from .background import is_notice
from .events import STOPPED
from .gates import answers
from .goal import GOAL
from .notes import note, quote


def undo_turn(agent) -> dict:
    """Take back the files of the last turn, and tell the model, which would otherwise rely on them."""
    done = agent.turns.undo()
    if done["files"]:
        agent._forget_executor()
        names = "\n".join(done["files"][:50])
        agent.messages.append(note("undo", f"The user has taken back what your last turn changed. These files are as they were before it:\n{names}"))
    return done


def file_reverted(agent, path: str) -> None:
    """The user has put one file back as it was before this conversation changed it (U6f)."""
    checkpoints.settle(path)
    agent._forget_executor()
    how = "it did not exist then, so it is gone now" if not Path(path).exists() else "read it again before you rely on it"
    agent.messages.append(note("undo", f"The user has put this file back as it was before this conversation changed it, {how}:\n{path}"))


def rewind(agent, count: int, text: str, files: bool = True, preview: bool = False) -> dict:
    """Go back to before the last `count` messages of the user, as if they had never been sent.
    text: the first of them, to be sure that the same one is meant. files: what was changed since
    then goes, too. preview: only say what that would be. Raises ValueError.

    A message that was added to a running turn has no snapshot of its own: going back to it
    takes back only the conversation. Its turn keeps its record, so that it can still be undone."""
    begin = 2 if agent.context.has_summary_prefix(agent.messages) else 0
    starts = [i for i in range(begin, len(agent.messages)) if agent.messages[i]["role"] == "user" and not is_notice(agent.messages[i])]
    if not 1 <= count <= len(starts):
        raise ValueError("this message is only in the summary any more")
    start = starts[-count]
    if typed_text(agent.messages[start]) != quote(text):
        raise ValueError("the conversation is not as expected")
    turns = sum(not agent.messages[i].get("added") for i in starts[-count:])  # those that go as a whole
    if agent.messages[start].get("added"):
        files = False
        if preview:
            return {"files": [], "kept": [], "commands": False, "known": True, "added": True}
    if preview:
        return agent.turns.describe_rewind(turns) if agent.turns is not None else {"files": [], "kept": [], "commands": False, "known": False}
    done = agent.turns.rewind(turns, files) if agent.turns is not None else {"files": [], "kept": []}
    before = constraints.current(agent.messages)
    agent._forget_executor()
    if agent.goal is not None and any(m["role"] == "user" and GOAL.match(typed_text(m).strip()) for m in agent.messages[start:]):
        agent.set_goal(None)
    del agent.messages[start:]
    if agent.events is not None and before != constraints.current(agent.messages):
        agent.events.emit("pins_changed", pins=list((constraints.current(agent.messages) or {}).values()))
    agent.restore_tasks()  # the list as it was then
    agent.task = None
    agent.resumed = None  # the turn that broke off may be gone, and with it what there is to go on with
    return done


def restore_tasks(agent) -> None:
    """The task list, as the last todo_write in the conversation wrote it."""
    if agent._todo is None:
        return
    written = [c for m in agent.messages for c in m.get("tool_calls") or () if c["function"]["name"] == "todo_write"]
    agent._todo.clear()
    last = next((i for i in range(len(agent.messages) - 1, -1, -1) if not is_notice(agent.messages[i])), None)
    if last is not None and _answered(agent.messages, last):
        return  # that turn is over, and its list with it, see Agent._turn
    if written:
        with contextlib.suppress(ValueError, TypeError):
            agent._todo.execute(**json.loads(written[-1]["function"]["arguments"]))


def recover(agent, reason: str) -> list[str] | None:
    """The program has stopped in the last turn (reason: "crashed"), or was closed in it ("closed").
    Calls without a result get one, so that the conversation can go on, and the next message brings
    a note of what happened. Returns the calls that did not finish, or None if there is nothing to go on
    with: the turn had ended but for its last lines."""
    last = next((i for i in range(len(agent.messages) - 1, -1, -1) if not is_notice(agent.messages[i])), None)
    stopped = last is None or _answered(agent.messages, last)
    if last is None or (stopped and (agent.goal is None or not agent.goal.active)):
        return None
    calls: list[str] = []
    asked = next((i for i in range(len(agent.messages) - 1, -1, -1) if agent.messages[i].get("tool_calls")), None)
    if asked is not None:
        end = asked + 1
        while end < len(agent.messages) and agent.messages[end]["role"] == "tool":
            end += 1
        answered = {m.get("tool_call_id") for m in agent.messages[asked + 1:end]}
        missing = [c for c in agent.messages[asked]["tool_calls"] if c["id"] not in answered]
        agent.messages[end:end] = [tool_message(c["id"], STOPPED) for c in missing]
        calls = [_described(c) for c in missing]
    why = "the program stopped unexpectedly" if reason == "crashed" else "the program was closed"
    text = f"Your last turn did not finish: {why} while it ran."
    if calls:
        text += (" These calls were running, and may have done only part of their work, a command perhaps only half:\n"
                 + "\n".join(f"- {c}" for c in calls))
    agent.resumed = text + ("\nCommands in the background have stopped, and so have servers they started. If you go on with "
                           "the work, first look at the files it touched, then continue with the step that was not finished.")
    return calls


def _answered(messages: list[dict], last: int) -> bool:
    """Is what stands there the end of a reply, and not of a step?"""
    if messages[last]["role"] == "tool":
        asked = next((i for i in range(last, -1, -1) if messages[i].get("tool_calls")), None)
        return asked is not None and answers(messages[asked]) and last - asked == len(messages[asked]["tool_calls"])
    return messages[last]["role"] == "assistant" and not messages[last].get("tool_calls")


def _described(call: dict) -> str:
    """A call as the model wrote it, in one short line."""
    name = call["function"]["name"]
    try:
        arguments = json.loads(call["function"]["arguments"])
    except (ValueError, TypeError):
        return name
    what = next((arguments[k] for k in ("command", "file_path", "path", "url", "task") if isinstance(arguments, dict) and isinstance(arguments.get(k), str)), "")
    what = " ".join(what.split())
    return f"{name}: {what[:120]}" if what else name
