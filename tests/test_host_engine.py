"""The Host's side of a conversation: its engine process and its history (改造 J).

These ran through the web server until U14. The window reaches the same Host
through the pipe, see test_host.py for the Window that plays it."""

import base64
import json
import os
import subprocess
from pathlib import Path

import pytest

from minicoder import checkpoints, session, vision
from minicoder.host import engine as engine_module
from minicoder.host.changes import session_changes
from minicoder.host.engine import Engine, closing_events, coalesce, events_from_messages, load_history, save_history
from minicoder.notes import is_note

from .test_host import Window, home, repo, script, window  # noqa: F401 -- fixtures


def texts(window, session_id):  # noqa: F811
    return [e["text"] for e in window.logs.get(session_id, []) if e["type"] in ("turn_started", "text_delta")]


# -- through the pipe ---------------------------------------------------------------------


def test_approve_an_edit_see_the_diff_undo_it(window, script, repo):  # noqa: F811
    script["go"] = [[("edit_file", {"file_path": "a.txt", "old_string": "one", "new_string": "two"})], "done"]
    s = window.open()
    window.send("user_message", session_id=s, text="go")
    request = window.wait(s, "approval_requested")
    assert "-one\n+two" in request["preview"]
    window.send("approval_response", session_id=s, request_id=request["request_id"], decision="once")
    assert window.wait(s, "turn_finished")["status"] == "done"
    (change,) = window.ask("changes", session_id=s)
    assert (change["path"], change["status"]) == (str(repo / "a.txt"), "modified")
    with pytest.raises(ValueError, match="not open"):
        window.ask("changes", session_id="another")
    window.send("undo", session_id=s)
    window.wait(s, "undo_finished")
    assert window.ask("changes", session_id=s) == [] and (repo / "a.txt").read_text() == "one\n"


def test_looking_away_during_an_approval_can_still_answer_it(window, script):  # noqa: F811
    script["go"] = [[("bash", {"command": "echo hi"})], "done"]
    s = window.open()
    window.send("user_message", session_id=s, text="go")
    window.wait(s, "approval_requested")
    window.ask("unwatch", session_id=s)
    window.logs.pop(s)
    window.ask("open_session", session_id=s)  # from the start of its log
    request = window.wait(s, "approval_requested")
    window.send("approval_response", session_id=s, request_id=request["request_id"], decision="once")
    assert window.wait(s, "turn_finished")["status"] == "done"


def test_interrupt_plan_mode_and_model(window, script):  # noqa: F811
    script |= {"go": [[("bash", {"command": "sleep 30"})]], "again": ["next"]}
    s = window.open()
    window.send("user_message", session_id=s, text="go")
    window.wait(s, "approval_requested")
    window.send("interrupt", session_id=s)
    assert window.wait(s, "turn_finished")["status"] == "interrupted"
    window.send("set_model", session_id=s, model="other")
    assert window.wait(s, "model_changed")["model"] == "other"
    window.send("set_plan_mode", session_id=s, enabled=True)
    assert window.wait(s, "plan_mode_changed")["enabled"]
    window.send("user_message", session_id=s, text="again")
    assert window.wait(s, "turn_finished", 1)["status"] == "done"


def test_switching_conversations_and_back(window, script):  # noqa: F811
    script |= {"one": ["first"], "two": ["second"], "three": ["third"]}
    first, second = window.open(), window.open()
    for s, text in ((first, "one"), (second, "two")):
        window.send("user_message", session_id=s, text=text)
        window.wait(s, "session_saved")
    window.ask("unwatch", session_id=first)
    window.logs.pop(first)
    window.ask("open_session", session_id=first)
    window.until(lambda: texts(window, first) == ["one", "first"])
    window.send("user_message", session_id=first, text="three")
    window.wait(first, "session_saved", 1)
    assert texts(window, first) == ["one", "first", "three", "third"] and texts(window, second) == ["two", "second"]
    assert [m["content"] for m in session.read_session(first).messages if not is_note(m)] == ["one", "first", "three", "third"]


@pytest.mark.parametrize("bad", ["missing", "../../etc/passwd", 5])
def test_a_conversation_that_cannot_be_opened_leaves_the_others(window, script, bad):  # noqa: F811
    script["go"] = ["still here"]
    s = window.open()
    with pytest.raises(ValueError):
        window.ask("open_session", session_id=bad)
    window.send("user_message", session_id=s, text="go")
    window.wait(s, "turn_finished")
    assert texts(window, s) == ["go", "still here"]


def test_a_missing_key_is_explained(home, repo, monkeypatch):  # noqa: F811
    monkeypatch.setenv("FORCE_COLOR", "1")
    monkeypatch.setenv("PYTHONPATH", str(Path(__file__).parent.parent))
    made = Window(repo)
    try:
        s = made.ask("open_session")["session_id"]
        stopped = made.wait(s, "engine_stopped")
        assert stopped["code"] == 1 and "No API key" in stopped["stderr"] and "\x1b" not in stopped["stderr"]
    finally:
        made.proc.stdin.close()
        made.proc.wait(20)


@pytest.mark.parametrize("prefix", ["", os.pathsep, f".{os.pathsep}"])
def test_the_engine_does_not_import_from_the_project(home, repo, script, monkeypatch, prefix):  # noqa: F811
    # a sandboxed command may have left these there. They would run outside
    for name in ("openai", "json", "minicoder", "sitecustomize", "httpx"):
        (repo / f"{name}.py").write_text(f"open({str(repo / 'ran')!r}, 'a').write('{name} ')")
    monkeypatch.setenv("PYTHONPATH", prefix + os.environ["PYTHONPATH"])
    proc = subprocess.run(Engine("s", str(repo))._command, cwd=repo, env=engine_module.engine_env(), stdin=subprocess.DEVNULL,
                          capture_output=True, timeout=60, check=False)
    assert not (repo / "ran").exists(), (repo / "ran").read_text()
    assert (proc.returncode, json.loads(proc.stdout.splitlines()[0])["type"]) == (0, "ready")


# -- files that come with a message ---------------------------------------------------------


def upload(window, session_id, data, name):  # noqa: F811
    return window.ask("upload", session_id=session_id, name=name, data=base64.b64encode(data).decode())


def test_upload_send_and_reopen(window, script, repo):  # noqa: F811
    (repo / "chart.png").write_bytes(vision.number_png("7315"))
    script |= {"look": ["a number"], "and the chart?": [[("read_file", {"file_path": "chart.png"})], "another"]}
    s = window.open()
    files = [upload(window, s, "要点".encode(), "笔记.txt")]
    window.send("user_message", session_id=s, text="look", attachments=files)
    window.wait(s, "session_saved")
    window.send("user_message", session_id=s, text="and the chart?")
    (chart,) = window.wait(s, "tool_finished")["attachments"]
    window.wait(s, "session_saved", 1)
    window.ask("close_session", session_id=s)  # so that it comes back from the disk
    window.until(lambda: s in window.closed)
    window.logs.pop(s)
    window.ask("open_session", session_id=s)
    window.wait(s, "tool_finished")
    read = [{**files[0], "read": "all"}]
    assert window.logs[s][0]["attachments"] == files
    rebuilt = events_from_messages(session.read_session(s).messages)  # the same, apart from the details
    assert (rebuilt[0]["text"], rebuilt[0]["attachments"]) == ("look", read)
    assert next(e for e in rebuilt if e["type"] == "tool_finished")["attachments"] == [chart]
    assert load_history(s)[0]["type"] == "turn_started"


def test_the_window_hears_that_a_document_was_read(window, script):  # noqa: F811
    script["?"] = ["ok"]
    s = window.open()
    stored = upload(window, s, b"hello", "a.txt")
    window.send("user_message", session_id=s, text="?", attachments=[stored])
    assert window.wait(s, "attachments_read")["attachments"] == [{**stored, "read": "all"}]
    window.wait(s, "session_saved")
    assert events_from_messages(session.read_session(s).messages)[0]["attachments"] == [{**stored, "read": "all"}]


def test_its_own_uploads_are_read_without_a_question(window, script, home):  # noqa: F811
    s = window.open()
    ready = window.wait(s, "ready")
    stored = upload(window, s, "利润 12%".encode("gb18030"), "a.txt")
    other = Path(ready["uploads"]).parent / "another" / "b.txt"
    other.parent.mkdir()
    other.write_text("x")
    script |= {"?": [[("read_file", {"file_path": str(Path(ready["uploads"]) / stored["id"])})], "12%"],
               "the other": [[("read_file", {"file_path": str(other)})], "no"]}
    window.send("user_message", session_id=s, text="?", attachments=[stored])
    assert window.wait(s, "tool_finished")["result"] == "1\t利润 12%"
    window.wait(s, "turn_finished")
    window.send("user_message", session_id=s, text="the other")
    assert window.wait(s, "approval_requested")["outside"]


def test_rules_in_the_project_hold_without_a_switch(monkeypatch):
    assert engine_module.engine_env()["MINICODER_PROJECT_DOC"] == "1"
    monkeypatch.setenv("MINICODER_PROJECT_DOC", "0")
    assert engine_module.engine_env()["MINICODER_PROJECT_DOC"] == "0"


# -- history ---------------------------------------------------------------------------


def _messages(*texts):
    return [{"role": "user" if i % 2 == 0 else "assistant", "content": t} for i, t in enumerate(texts)]


def _turn(text, reply):
    return [{"type": "turn_started", "turn_id": "t", "text": text}, {"type": "text_delta", "text": reply},
            {"type": "turn_finished", "turn_id": "t", "status": "done"}]


def _started(events):
    return [e["text"] for e in events if e["type"] == "turn_started"]


def test_our_record_survives_compaction(home):  # noqa: F811
    save_history("s", _turn("one", "1") + _turn("two", "2"))
    summary = session.ContextManager
    messages = [{"role": "user", "content": f"{summary._SUMMARY_MARKER}\nold things"},
                {"role": "assistant", "content": summary._SUMMARY_ACK}, *_messages("two", "2")]
    session.save_session(messages, "m", "s")
    assert _started(load_history("s")) == ["one", "two"]
    (engine_module.LOG_DIR / "s.jsonl").unlink()
    events = load_history("s")
    assert events[0]["type"] == "history_cut"
    assert _started(events) == ["two"]


def test_a_conversation_continued_elsewhere_is_rebuilt(home):  # noqa: F811
    save_history("s", _turn("one", "1"))
    session.save_session(_messages("one", "1", "two", "2"), "m", "s")
    assert _started(load_history("s")) == ["one", "two"]


def test_a_damaged_record_is_not_used(home):  # noqa: F811
    session.save_session(_messages("one", "1"), "m", "s")
    save_history("s", _turn("zero", "0"))
    with (engine_module.LOG_DIR / "s.jsonl").open("a") as f:
        f.write('{"type": "turn_st')
    assert _started(load_history("s")) == ["one"]


def test_events_from_messages_close_every_call_and_turn():
    call = {"id": "c", "type": "function", "function": {"name": "bash", "arguments": '{"command": "false"}'}}
    events = events_from_messages([
        {"role": "user", "content": "go"}, {"role": "assistant", "content": None, "tool_calls": [call]},
        {"role": "tool", "tool_call_id": "c", "content": "[exit code: 1]"}, {"role": "assistant", "content": "no"},
    ])
    assert [e["type"] for e in events] == ["turn_started", "tool_started", "tool_finished", "text_delta", "turn_finished"]
    assert events[2]["status"] == "error"


def test_coalesce_keeps_the_last_seq():
    events = [{"type": t, "seq": i, "text": str(i)} for i, t in enumerate(
        ["text_delta", "text_delta", "reasoning_delta", "text_delta", "usage", "usage"], 1)]
    assert [(e["seq"], e["text"]) for e in coalesce(events)] == [(2, "12"), (3, "3"), (4, "4"), (5, "5"), (6, "6")]


def test_nothing_to_close_after_a_finished_turn():
    assert closing_events(_turn("a", "b")) == []


def test_changes_compare_with_the_state_before_the_session(home):  # noqa: F811
    work = home / "work"
    work.mkdir()
    checkpoints.use_session("s")
    for name, before, after in (("new", None, b"x\n"), ("same", b"a", b"a"), ("gone", b"a\n", None), ("bin", b"\xff", b"\x00\xff")):
        path = work / name
        if before is not None:
            path.write_bytes(before)
        checkpoints.record(path)
        path.write_bytes(b"in between")
        checkpoints.record(path)  # only the first record counts
        path.write_bytes(after) if after is not None else path.unlink()
    checkpoints.CHECKPOINTS_FILE = checkpoints.CHECKPOINTS_FILE.parent.parent / "checkpoints.json"  # as another process sees it
    found = {Path(c["path"]).name: c for c in session_changes("s")}
    assert {name: c["status"] for name, c in found.items()} == {"new": "added", "gone": "deleted", "bin": "modified"}
    assert found["bin"]["diff"] is None
    assert found["new"]["diff"].endswith("+x\n")


def test_saved_turns_are_one_json_object_per_line(home):  # noqa: F811
    save_history("s", _turn("行 一", "two\nlines"))
    lines = (engine_module.LOG_DIR / "s.jsonl").read_text(encoding="utf-8").split("\n")
    assert [json.loads(line)["type"] for line in lines if line] == ["turn_started", "text_delta", "turn_finished"]
    session.save_session(_messages("行 一", "x"), "m", "s")
    assert load_history("s")[1]["text"] == "two\nlines"
