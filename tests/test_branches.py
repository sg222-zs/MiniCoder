"""U7b: branches of a conversation (host/branches.py)."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from minicoder import Agent, attachments, checkpoints, session
from minicoder.demo import ScriptedLLM
from minicoder.host import branches, worktrees
from minicoder.host import engine as engine_module
from minicoder.host.engine import events_from_messages
from minicoder.llm import LLMResponse, ToolCall
from minicoder.notes import is_note
from minicoder.permissions import Permission
from minicoder.snapshots import Turns
from minicoder.tools.bash import set_tracked_cwd
from minicoder.tools.write import WriteFileTool

ID = "session_20261218_100000_abcdef12"


def git(where, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-C", str(where), *args],
                          check=True, capture_output=True, text=True).stdout


@pytest.fixture
def work(tmp_path, monkeypatch):
    monkeypatch.setattr(session, "SESSIONS_DIR", tmp_path / "sessions")
    monkeypatch.setattr(engine_module, "LOG_DIR", tmp_path / "web")
    monkeypatch.setattr(worktrees, "COPIES", tmp_path / "copies")
    monkeypatch.setattr(worktrees, "RECORDS", tmp_path / "records")
    folder = tmp_path / "work"
    folder.mkdir()
    (folder / "a.txt").write_text("0\n")
    git(folder, "init", "-q")
    git(folder, "add", "-A")
    git(folder, "commit", "-qm", "start")
    monkeypatch.chdir(folder)
    set_tracked_cwd(None)
    yield folder
    set_tracked_cwd(None)


def write(text):
    return LLMResponse(tool_calls=[ToolCall(id="w", name="write_file", arguments={"file_path": "a.txt", "content": text})])


def conversation(folder, picture=None):
    """Three turns, each writes a.txt: 1, 2, 3. Saved as the engine saves it."""
    checkpoints.use_session(ID)
    agent = Agent(llm=ScriptedLLM([write("1\n"), LLMResponse(content="one"), write("2\n"), LLMResponse(content="two"),
                                   write("3\n"), LLMResponse(content="three")]),
                  tools=[WriteFileTool()], permission=Permission(allow_all=True, workspace=str(folder)))
    agent.turns = Turns(ID, str(folder))
    agent.chat("first", attachments=[picture] if picture else ())
    agent.chat("second")
    agent.chat("third")
    session.save_session(agent.messages, "m", ID, cwd=str(folder))
    return agent


def said(messages):
    return [m["content"] for m in messages if m["role"] == "user" and not is_note(m)]


def test_a_branch_from_the_middle_leaves_the_other_one_as_it_was(work):
    conversation(work)
    before = (session.SESSIONS_DIR / f"{ID}.json").read_bytes()
    plan = branches.preview(ID, 2, "second")
    assert plan["name"] == "first（分支 1）" and not plan["latest"] and plan["git"]
    assert [f["path"] for f in plan["files"]] == [str(work / "a.txt")]  # what "rewind" would change
    made = branches.branch(ID, 2, "second", "try another way")
    assert (session.SESSIONS_DIR / f"{ID}.json").read_bytes() == before  # not one byte
    copy = session.read_session(made["session_id"])
    assert said(copy.messages) == ["first"] and copy.title == "try another way"
    assert copy.forked_from == {"session_id": ID, "messages": 1, "title": "first"}
    assert "files are as they are now" in copy.messages[-1]["content"]
    assert (work / "a.txt").read_text() == "3\n"
    # saving again keeps where it came from, and the next one is numbered on
    session.save_session(copy.messages, "m", made["session_id"], cwd=copy.cwd)
    assert session.read_session(made["session_id"]).forked_from["session_id"] == ID
    assert branches.preview(ID, 0, None)["name"] == "first（分支 2）"


def test_from_the_beginning_and_from_the_end(work):
    conversation(work)
    assert said(session.read_session(branches.branch(ID, 3, "first", "b")["session_id"]).messages) == []
    latest = session.read_session(branches.branch(ID, 0, None, "c")["session_id"])
    assert said(latest.messages) == ["first", "second", "third"] and latest.messages[-2]["content"] == "three"
    assert branches.preview(ID, 0, None)["latest"]
    with pytest.raises(ValueError, match="not as expected"):
        branches.branch(ID, 1, "second", "d")
    with pytest.raises(ValueError, match="nothing to take back"):
        branches.branch(ID, 0, None, "e", files="rewind")


def test_pictures_go_along_and_stay_when_the_other_one_is_deleted(work):
    stored = attachments.store(b"\x89PNG\r\n\x1a\n" + b"0" * 64, "shot.png", attachments.folder(ID))
    conversation(work, stored)
    made = branches.branch(ID, 0, None, "b")
    shutil.rmtree(attachments.folder(ID))
    copy = session.read_session(made["session_id"])
    path = copy.messages[0]["attachments"][0]["path"]
    assert path.startswith(str(attachments.folder(made["session_id"]))) and Path(path).read_bytes().startswith(b"\x89PNG")
    assert str(attachments.folder(ID)) not in json.dumps(copy.messages)


def test_rewind_takes_the_files_back_and_tells_the_other_conversation(work):
    conversation(work)
    (work / "b.txt").write_text("the user's own\n")
    made = branches.branch(ID, 2, "second", "b", files="rewind")
    assert (work / "a.txt").read_text() == "1\n" and (work / "b.txt").read_text() == "the user's own\n"
    assert made["files"] == [str(work / "a.txt")]
    assert "taken back to how they were" in session.read_session(made["session_id"]).messages[-1]["content"]
    told = session.read_session(ID).messages[-1]
    assert is_note(told, "undo") and "a.txt" in told["content"]
    # the branch has no record of the other's turns: an undo there takes nothing back
    assert Turns(made["session_id"], str(work)).describe() is None


def test_a_file_changed_since_stays_as_it_is(work):
    conversation(work)
    (work / "a.txt").write_text("the user's\n")
    made = branches.branch(ID, 1, "third", "b", files="rewind")
    assert (work / "a.txt").read_text() == "the user's\n" and made["kept"] == [str(work / "a.txt")]


def test_a_copy_of_its_own_has_the_uncommitted_files_of_that_point(work):
    conversation(work)
    made = branches.branch(ID, 1, "third", "b", files="worktree")
    copy = session.read_session(made["session_id"])
    record = worktrees.find(made["session_id"])
    assert copy.cwd == worktrees.folder(record) != str(work)
    inside = Path(copy.cwd) / "a.txt"
    assert inside.read_text() == "2\n"  # as before the third turn, never committed
    inside.write_text("in the copy\n")
    assert (work / "a.txt").read_text() == "3\n"
    assert "copy of its own" in copy.messages[-1]["content"]
    # a branch of a conversation in a copy gets one of its own, in the same project
    again = branches.branch(made["session_id"], 0, None, "c")
    assert worktrees.find(again["session_id"])["project"] == record["project"] == str(work)


def test_a_message_that_joined_a_turn_cannot_take_the_files_back(work):
    conversation(work)
    saved = session.read_session(ID)
    messages = [*saved.messages, {"role": "user", "content": "also", "added": True}, {"role": "assistant", "content": "ok"}]
    session.save_session(messages, "m", ID, cwd=str(work))
    assert branches.preview(ID, 1, "also")["added"]
    with pytest.raises(ValueError):
        branches.branch(ID, 1, "also", "b", files="rewind")
    assert said(session.read_session(branches.branch(ID, 1, "also", "b")["session_id"]).messages) == ["first", "second", "third"]


def test_the_note_of_the_branch_is_not_shown_as_a_message(work):
    conversation(work)
    made = branches.branch(ID, 1, "third", "b")
    shown = events_from_messages(session.read_session(made["session_id"]).messages)
    assert [e["text"] for e in shown if e["type"] == "turn_started"] == ["first", "second"]
