"""A real conversation, recorded for the page's own tests (改造 R1).

The page describes the protocol a second time, as TypeScript types. The
recording keeps both descriptions together: ui/test/recorded.ts must fit the types
to compile, and here it must still have the shape of what the host says today.
After a change of the protocol write it again, then repair what does not compile:

    MINICODER_RECORD=1 python -m pytest tests/test_recorded.py
"""

import json
import os
import re
import signal
import subprocess
from pathlib import Path

import pytest

from minicoder import vision

from .test_host import edit, home, repo, script, window  # noqa: F401 -- fixtures

FILE = Path(__file__).parent.parent / "ui" / "test" / "recorded.ts"
HEAD = """\
// Written by tests/test_recorded.py, which says how. Do not edit.
import type { HostMessage, Methods } from "../src/protocol.ts";

"""
RECORD = bool(os.environ.get("MINICODER_RECORD"))  # read here: the fixtures clear such variables
OPAQUE = ("arguments",)  # of tools: the page takes them as they come


@pytest.mark.skipif(os.name == "nt", reason="the recording has the paths and signals of POSIX")
def test_the_recording_is_up_to_date(window, script, home, repo):  # noqa: F811
    messages, results = record(window, script, home)
    text = json.dumps([messages, results], ensure_ascii=False)
    # what is different in each run
    for found, name in {str(Path(__file__).resolve().parent.parent): "/opt/minicoder",  # where the built-in skills are
                        str(home.resolve()): "/home/me", str(home.resolve().parent): "/home", **{i: f"session_{n}" for n, i in enumerate(dict.fromkeys(
            re.findall(r"session_\d{8}_\d{6}_\w{8}", text)), 1)}}.items():
        text = text.replace(found, name)
    for n, stream in enumerate(dict.fromkeys(re.findall(r'"stream": "(\w+)"', text)), 1):
        text = text.replace(stream, f"stream{n}")
    messages, results = json.loads(text)
    if RECORD:
        lines = ",\n".join("  " + json.dumps(m, ensure_ascii=False) for m in messages)
        answers = ",\n".join(f"  {k}: {json.dumps(v, ensure_ascii=False)}" for k, v in results.items())
        FILE.write_text(f"{HEAD}export const messages = [\n{lines},\n] satisfies HostMessage[];\n\n"
                        f"export const results = {{\n{answers},\n}} satisfies {{ [M in keyof Methods]?: Methods[M][1] }};\n", encoding="utf-8")
    body = FILE.read_text(encoding="utf-8")
    before = [json.loads(line.strip().rstrip(",")) for line in body.split("export const messages = [\n")[1].split("\n]")[0].split("\n")]
    answered = dict(line.strip().rstrip(",").split(": ", 1) for line in body.split("export const results = {\n")[1].split("\n}")[0].split("\n"))
    assert shapes(events(messages)) == shapes(events(before)), "the protocol has changed: see the top of this file"
    assert {k: shape([v]) for k, v in results.items()} == {k: shape([json.loads(v)]) for k, v in answered.items()}


def record(window, script, home):  # noqa: F811
    script |= {
        "fix it": [[("read_file", {"file_path": "a.txt"}), ("grep", {"pattern": "one"})],
                   "not reached: the step is the number of results so far",
                   [("todo_write", {"tasks": [{"content": "look", "status": "done"}, {"content": "fix", "status": "in_progress"}]})],
                   edit("two"), [("bash", {"command": "exit 3"})], "**Done.**"],
        "wait": [[("bash", {"command": "sleep 30"})]],
        "auto": [[("bash", {"command": "make it"})]],
        "plan": ["1. think"],
        "look": ["a text"],
        "why": ["because"],
    }
    session_id = window.open()
    results = {}

    def ask(method, **fields):
        results[method] = window.ask(method, **fields)
        return results[method]

    def say(text, nth, **fields):
        window.send("user_message", session_id=session_id, text=text, **fields)
        return lambda kind="turn_finished": window.wait(session_id, kind, nth)

    ended = say("fix it", 0)
    window.allow(session_id, 0)
    window.allow(session_id, 1, "deny")
    ended()
    ended("session_saved")
    ask("changes", session_id=session_id)
    ask("projects")
    ask("branch", session_id=session_id)
    ask("project_branch", project=str((home / "cart").resolve()))
    ask("show_file", session_id=session_id, path="a.txt")
    ask("find_files", session_id=session_id, query="a")
    ask("list_folder", session_id=session_id, path="")
    ended = say("wait", 1)
    window.allow(session_id, 2)
    window.until(lambda: window.find(session_id, "approval_resolved", 2))
    # while it runs: a message that waits, and is taken back (U6b)
    window.send("user_message", session_id=session_id, text="never mind", id="w1")
    window.send("withdraw_message", session_id=session_id, id="w1")
    window.wait(session_id, "message_withdrawn")
    window.send("interrupt", session_id=session_id)
    ended()
    window.send("undo", session_id=session_id)
    window.wait(session_id, "undo_finished")
    for preview in (True, False):
        window.send("undo_turn", session_id=session_id, preview=preview)
        window.wait(session_id, "turn_undo_planned" if preview else "turn_undone")
    ask("skills", session_id=session_id)
    window.send("set_mode", session_id=session_id, mode="auto")
    say("auto", 2)()
    window.send("set_mode", session_id=session_id, mode="plan")
    window.send("set_model", session_id=session_id, model="another")
    window.wait(session_id, "model_changed")
    say("plan", 3)()
    note = home / "note.txt"
    note.write_text("a note")
    file = ask("add_project", path=str(home / "cart")) and window.ask("attach_file", session_id=session_id, path=str(note))
    results["upload"] = file
    del results["add_project"]
    say("look", 4, attachments=[file])()
    vision.VISION_FILE = home / "home" / ".minicoder" / "vision.json"
    vision.remember("127.0.0.1 another", False)
    (home / "a.png").write_bytes(vision.number_png("4827"))
    picture = window.ask("attach_file", session_id=session_id, path=str(home / "a.png"))
    window.send("user_message", session_id=session_id, text="see", attachments=[picture])
    window.wait(session_id, "message_refused")
    window.send("user_message", session_id=session_id, text="")
    window.wait(session_id, "message_refused", 1)
    window.send("undo", session_id="nobody")
    window.until(lambda: window.problems)
    say("why", 5)()
    window.send("rewind", session_id=session_id, turns=1, text="why", preview=True)
    window.wait(session_id, "rewind_planned")
    window.send("rewind", session_id=session_id, turns=1, text="why")
    window.wait(session_id, "rewound")
    window.send("compact", session_id=session_id)
    window.wait(session_id, "compact_finished")
    window.send("side_question", session_id=session_id, text="why")
    window.wait(session_id, "side_finished")
    ask("settings")
    ask("rules")
    ask("save_settings", values={"code_search": True})
    for name in ("settings", "save_settings"):  # they have the port of this run
        results[name]["providers"][0] |= {"base_url": "https://api.example.com/v1", "endpoint": "https://api.example.com/v1"}
    ask("instructions", project=str(home / "cart"))

    copy = window.open(worktree=True)
    ask("worktree", session_id=copy)
    window.send("user_message", session_id=copy, text="wait")
    window.wait(copy, "approval_requested")
    os.kill(engine_of(window.proc.pid, copy), signal.SIGKILL)
    window.wait(copy, "engine_stopped")
    window.ask("close_session", session_id=copy)
    window.until(lambda: copy in window.closed)
    return [m for m in list(window.messages) if m["type"] != "response"], results


def engine_of(host, session_id):
    found = subprocess.run(["pgrep", "-P", str(host), "-f", session_id], capture_output=True, text=True, check=False).stdout.split()
    if not found:
        pytest.skip("needs pgrep")
    return int(found[0])


# -- shapes: which fields there are, and what kind of value each has --------------------


def events(messages):
    """Each kind of message, and each kind of event. How events are split into messages depends on the time."""
    for m in messages:
        yield from ({"event": True, **e} for e in m["events"]) if m["type"] == "events" else [m]


def shapes(items):
    kinds = {}
    for item in items:
        kinds.setdefault(("event " if "event" in item else "") + item["type"], []).append(item)
    return {kind: shape(found) for kind, found in kinds.items()}


def shape(values):
    """Of all the values that were found in one place."""
    objects, lists = [v for v in values if isinstance(v, dict)], [v for v in values if isinstance(v, list)]
    kinds = {"null" if v is None else "boolean" if isinstance(v, bool) else "number" if isinstance(v, (int, float)) else "string"
             for v in values if not isinstance(v, (dict, list))}
    fields = {key: shape([o[key] for o in objects if key in o]) if key not in OPAQUE else "anything" for o in objects for key in o}
    optional = {key for key in fields if any(key not in o for o in objects)}
    return {"values": kinds, "fields": fields, "optional": optional, "items": shape([i for one in lists for i in one]) if lists else None}
