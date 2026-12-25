"""Branches of a conversation (U7b): another way from one of its messages on.

The branch is a conversation of its own, which begins with the messages of the
other one up to that point. The other one stays as it was, and nothing is ever
merged back: that is what git is for. A branch is made from what is saved, so a
conversation that runs meanwhile is not interrupted.

    messages     up to the message, or all of them. Attachments are copied, so the
                 branch keeps its pictures if the other conversation is deleted
    not along    messages that wait, the undo record (an undo in the branch must not
                 take back what the other one did), commands in the background
    the files    "keep": as they are now. "rewind": as they were at that point, which
                 the other conversation is told of, since it works in the same folder.
                 "worktree": a copy of its own, with the files as they were at that point

The model of the branch is told so in a note, with what may differ: the history
says "I changed A", and A may be as it was before, or changed since.

Which message: `turns`, the number of the user's messages from the end, those that
joined a running turn included (as for rewind in agent.py), and `text`, the first of
them, to make sure. 0: all of it.
"""

import json
import os
import shutil

from .. import attachments
from ..attachments import typed_text
from ..background import is_notice
from ..context import ContextManager
from ..notes import note, quote
from ..runs import WorkspaceWriter
from ..session import SavedSession, _first_words, _new_session_id, _write_session, list_sessions, read_session, save_session
from ..snapshots import Turns
from . import engine, history, projects, worktrees

FILES = ("keep", "rewind", "worktree")


def _cut(saved: SavedSession, turns: int, text: str | None):
    """Return retained messages, discarded inputs and an optional older event boundary."""
    messages = saved.messages
    begin = 2 if ContextManager.has_summary_prefix(messages) else 0
    starts = [i for i in range(begin, len(messages)) if messages[i]["role"] == "user" and not is_notice(messages[i])]
    if type(turns) is not int or turns < 0:
        raise ValueError("turns must be a number")
    if turns == 0:
        return messages, [], None
    if turns > len(starts):
        if not begin:
            raise ValueError("this message is only in the summary any more")
        # Earlier than the model window. Do not inherit a later summary,
        # attachment, task, or tool call. Only this exact event prefix survives.
        events = history.visible(engine.load_history(saved.session_id))
        inputs = [(i, e) for i, e in enumerate(events) if e["type"] in history.INPUTS]
        if turns > len(inputs) or inputs[-turns][1].get("text") != text:
            raise ValueError("the conversation is not as expected")
        before = events[:inputs[-turns][0]]
        gone = [{"added": e["type"] == "message_added"} for _, e in inputs[-turns:]]
        pins = next((e["pins"] for e in reversed(before) if e["type"] == "pins_changed"), [])
        head = {"role": "user", "content": ContextManager._SUMMARY_MARKER +
                "\nThis branch starts in archived history. Use history_search to look up earlier work."}
        if pins:
            head["pins"] = {p["name"]: p for p in pins}
        prefix = [head, {"role": "assistant", "content": ContextManager._SUMMARY_ACK}] if before else []
        return prefix, gone, before
    cut = starts[-turns]
    if not isinstance(text, str) or typed_text(messages[cut]) != quote(text):
        raise ValueError("the conversation is not as expected")
    return messages[:cut], [messages[i] for i in starts[-turns:]], None


def preview(session_id: str, turns: int, text: str | None) -> dict:
    """What branching there would mean: the name it gets, and what taking the files back would do.
    added: the message joined a running turn, so the files cannot go back to before it."""
    saved = read_session(session_id)
    _, gone, archived = _cut(saved, turns, text)
    record = worktrees.find(saved.session_id)
    cwd = worktrees.folder(record) if record is not None else saved.cwd
    added = bool(gone) and bool(gone[0].get("added"))
    found = {"files": [], "kept": [], "commands": False, "known": False}
    if archived is None and gone and not added and cwd and os.path.isdir(cwd):
        found = Turns(saved.session_id, cwd, offline=True).describe_rewind(sum(not m.get("added") for m in gone))
    title = saved.title or engine_title(saved)
    others = sum(1 for s in list_sessions() if (s.get("forked_from") or {}).get("session_id") == saved.session_id)
    return {**found, **({"archived": True} if archived is not None else {}), "turns": turns, "added": added, "latest": not gone, "name": f"{title}（分支 {others + 1}）"[:120],
            "git": bool(cwd) and projects.in_repository(cwd), "worktree": record is not None}


def engine_title(saved: SavedSession) -> str:
    return (_first_words({"messages": saved.messages, "first": saved.first}) or "对话")[:40]


def branch(session_id: str, turns: int, text: str | None, name: str, files: str = "keep", *, with_draft=False) -> dict:
    """Make the branch. Returns {"session_id", "files": taken back, "kept"}. Raises ValueError, OSError.
    The caller has made sure that the other conversation does not run, if the files go back."""
    if files not in FILES:
        raise ValueError(f"files must be one of: {', '.join(FILES)}")
    if not isinstance(name, str) or not name.strip():
        raise ValueError("a branch needs a name")
    saved = read_session(session_id)
    retained, gone, archived = _cut(saved, turns, text)
    if archived is not None and files != "keep":
        raise ValueError("Archived branches can only keep the current files")
    full = sum(not m.get("added") for m in gone)  # the turns that go as a whole; the snapshots count those
    record = worktrees.find(saved.session_id)
    cwd = worktrees.folder(record) if record is not None else saved.cwd
    if not cwd or not os.path.isdir(cwd):
        raise ValueError(f"the folder is gone: {cwd}")
    if files == "rewind" and (not gone or gone[0].get("added")):
        raise ValueError("nothing to take back here")
    new = _new_session_id()
    told, done = [], {"files": [], "kept": []}
    # a conversation in a worktree gets one for its branch too, or it would be a project of its own
    if files == "worktree" or record is not None:
        project = record["project"] if record is not None else cwd
        # "keep": the files as they are in the other copy now; otherwise as they were at that point
        tree, exact = Turns(saved.session_id, cwd, offline=True).state_at(0 if files == "keep" else full)
        copy = worktrees.create(project, new)
        try:
            worktrees.fill(copy, tree, Turns(saved.session_id, cwd).objects)
        except (OSError, ValueError):
            worktrees.remove(copy, discard=True)
            raise
        cwd = worktrees.folder(copy)
        told.append(f"This branch works in a copy of its own, {cwd}, on the git branch {copy['branch']}. "
                    + ("Its files are as they are in the other conversation's copy now, not as they were at this point."
                       if files == "keep" else "Its files are as they were at this point of the conversation."
                       if exact else "What the files were like at this point is not known any more: they are as they were when the branch was made.")
                    + " Files that git ignores (.env, node_modules and the like) are not in it.")
    elif files == "rewind":
        with WorkspaceWriter(cwd):
            done = Turns(saved.session_id, cwd, offline=True).bring_back(full)
        told.append(f"The files were taken back to how they were at this point of the conversation: {len(done['files'])} of them."
                    + (f" These were changed since by someone else and stay as they are: {', '.join(done['kept'][:20])}." if done["kept"] else ""))
    else:
        told.append("The files are as they are now, not as they were at this point: the other conversation may have changed them since.")
    prefix = _moved(retained, saved.session_id, new)
    prefix.append(note("branch", "This conversation is a branch of another one: everything above was said there. From here on it goes "
                       "its own way, and the other conversation does not know of it. " + " ".join(told)
                       + " Read a file again before you rely on what the history says about it."))
    begin = 2 if ContextManager.has_summary_prefix(retained) else 0
    kept = sum(m["role"] == "user" and not is_notice(m) for m in retained[begin:])
    origin = {"session_id": saved.session_id, "messages": kept, "title": saved.title or engine_title(saved)}
    if with_draft and gone:
        if archived is None:
            draft = attachments.public(gone[0].get("attachments", []))
        else:
            inputs = [e for e in history.visible(engine.load_history(saved.session_id)) if e["type"] in history.INPUTS]
            draft = inputs[-turns].get("attachments", []) if len(inputs) >= turns and inputs[-turns]["text"] == text else []
        if draft:
            origin["draft_files"] = [item["id"] for item in draft]
    _write_session(prefix, saved.model, new, create_only=True, cwd=cwd, title=name.strip()[:120], forked_from=origin)
    engine.inherit_history(saved, new, prefix, archived)
    for suffix in (".service", ".effort"):  # the model service and how long it thinks
        source = engine.LOG_DIR / f"{saved.session_id}{suffix}"
        if source.is_file():
            shutil.copyfile(source, engine.LOG_DIR / f"{new}{suffix}")
    if files == "rewind" and done["files"]:
        tell_original(saved.session_id, done["files"])
    return {"session_id": new, **done}


def _moved(messages: list[dict], old: str, new: str) -> list[dict]:
    """The messages, with their attachments in a folder of the branch's own: a copy of the other's."""
    source, target = attachments.folder(old), attachments.folder(new)
    # Copy only files referenced before the cut. The uploads folder can
    # also contain future messages and attachments still in the draft.
    for message in messages:
        for item in message.get("attachments", ()):
            path = attachments.stored(os.path.basename(item.get("path", "")), source)
            if path and not path.is_symlink():
                target.mkdir(parents=True, exist_ok=True, mode=0o700)
                shutil.copyfile(path, target / path.name)
    text = json.dumps(messages, ensure_ascii=False)
    return json.loads(text.replace(json.dumps(str(source), ensure_ascii=False)[1:-1],
                                   json.dumps(str(target), ensure_ascii=False)[1:-1]))


def tell_original(session_id: str, files: list[str]) -> None:
    """The other conversation works in the same folder, so it hears that the files went back."""
    saved = read_session(session_id)
    names = "\n".join(files[:50])
    told = note("undo", f"In a branch of this conversation, the user has taken the files back to how they were earlier. These are as they were then:\n{names}")
    save_session([*saved.messages, told], saved.model, saved.session_id, cwd=saved.cwd,
                 task=saved.task, unfinished=saved.unfinished, goal=saved.goal)
