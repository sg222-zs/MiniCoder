"""Undo a whole turn, whatever has changed the files."""

import subprocess
import time
from pathlib import Path

import pytest

from minicoder import Agent, checkpoints, snapshots
from minicoder.demo import ScriptedLLM
from minicoder.llm import LLMResponse, ToolCall
from minicoder.notes import is_note
from minicoder.permissions import Permission
from minicoder.snapshots import Turns
from minicoder.tools.bash import BashTool, set_tracked_cwd
from minicoder.tools.edit import EditFileTool
from minicoder.tools.write import WriteFileTool


def git(where, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-C", str(where), *args],
                          check=True, capture_output=True, text=True).stdout


@pytest.fixture
def work(tmp_path, monkeypatch):
    folder = tmp_path / "work"
    (folder / "src").mkdir(parents=True)
    (folder / "src" / "a.py").write_text("one\n")
    (folder / "old.txt").write_text("old\n")
    (folder / ".gitignore").write_text("ignored/\n")
    git(folder, "init", "-q")
    git(folder, "add", "-A")
    git(folder, "commit", "-qm", "x")
    monkeypatch.chdir(folder)
    set_tracked_cwd(None)
    yield folder
    set_tracked_cwd(None)


def bash(command):
    return LLMResponse(tool_calls=[ToolCall(id="b", name="bash", arguments={"command": command})])


def write(path, content):
    return LLMResponse(tool_calls=[ToolCall(id="w", name="write_file", arguments={"file_path": str(path), "content": content})])


def agent(folder, *script):
    made = Agent(llm=ScriptedLLM([*script, LLMResponse(content="done")]), tools=[BashTool(), WriteFileTool(), EditFileTool()],
                 permission=Permission(allow_all=True, workspace=folder))
    made.turns = Turns("s", str(folder))
    made.chat("go")
    return made


def everything(folder):
    return {str(p.relative_to(folder)): p.read_bytes() for p in folder.rglob("*") if p.is_file()}


def test_what_commands_and_edits_have_changed_comes_back(work):
    (work / "mine.txt").write_text("not committed\n")
    (work / "staged.txt").write_text("staged\n")
    git(work, "add", "staged.txt")
    before, status = everything(work), git(work, "status", "--porcelain")
    made = agent(work, write(work / "src" / "a.py", "two\n"), bash("rm -rf old.txt mine.txt && mkdir -p new/deep && echo x > new/deep/f && echo y >> src/a.py"))
    assert not (work / "mine.txt").exists()
    plan = made.turns.describe()
    assert sorted(Path(p).relative_to(work).as_posix() for p in plan["files"]) == ["mine.txt", "new/deep/f", "old.txt", "src/a.py"] and plan["commands"]
    made.undo_turn()
    assert everything(work) == before and git(work, "status", "--porcelain") == status  # also what git itself keeps
    assert not (work / "new").exists()
    assert is_note(made.messages[-1], "undo") and "mine.txt" in made.messages[-1]["content"]
    assert made.turns.describe() is None and checkpoints.pending() == 0


def test_a_file_that_was_changed_afterwards_stays(work):
    made = agent(work, bash("echo agent > old.txt; echo agent > src/a.py"))
    (work / "old.txt").write_text("the user went on\n")
    done = made.undo_turn()
    assert (work / "old.txt").read_text() == "the user went on\n" and (work / "src" / "a.py").read_text() == "one\n"
    assert done["kept"] == [str(work / "old.txt")]


def test_turns_are_undone_one_after_the_other_also_after_a_restart(work):
    made = agent(work, bash("echo 1 > old.txt"))
    made.llm._turns = [bash("echo 2 > old.txt"), LLMResponse(content="x"), LLMResponse(content="only talk")]
    made.chat("again")
    made.chat("?")
    assert made.turns.last is None  # this one has changed nothing
    again = Turns("s", str(work))
    again.undo()
    assert (work / "old.txt").read_text() == "1\n"
    again.undo()
    assert (work / "old.txt").read_text() == "old\n"


def test_the_repository_gets_nothing_from_it(work):
    def objects():
        return sorted(str(p) for p in (work / ".git").rglob("*"))
    before = objects()
    agent(work, bash("echo 1 > old.txt"))
    assert objects() == before


def test_only_looking_takes_no_snapshot(work, monkeypatch):
    monkeypatch.setattr(snapshots, "take", lambda *a: pytest.fail("not needed"))
    assert agent(work, bash("git status")).turns.describe() is None


def test_without_git_only_the_edit_tools(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    set_tracked_cwd(None)
    (tmp_path / "a").write_text("1")
    made = agent(tmp_path, write(tmp_path / "a", "2"), write(tmp_path / "a", "3"), write(tmp_path / "b", "3"), bash("echo > c"))
    assert made.turns.last == {"commands": False, "problem": "no git repository"}
    assert made.turns.describe()["files"] == [str(tmp_path / "a"), str(tmp_path / "b")]
    made.undo_turn()
    assert (tmp_path / "a").read_text() == "1" and not (tmp_path / "b").exists() and (tmp_path / "c").exists()


def test_files_elsewhere_come_back_if_an_edit_tool_changed_them(work, tmp_path):
    other = tmp_path / "other.txt"
    other.write_text("1")
    made = agent(work, write(other, "2"), bash("echo 1 > old.txt"))
    assert len(made.turns.describe()["files"]) == 2
    made.undo_turn()
    assert other.read_text() == "1" and (work / "old.txt").read_text() == "old\n"


def test_too_much_is_not_copied(work, monkeypatch):
    monkeypatch.setattr(snapshots, "MAX_NEW", 10)
    (work / "video").write_bytes(b"x" * 100)
    made = agent(work, bash("echo 1 > old.txt"))
    assert made.turns.describe() is None and "too much" in made.turns.problem


def test_a_change_of_the_same_size_in_the_same_second_is_seen(work):
    """Git remembers times in seconds. It looks twice if a file is as old as its index, which a
    copy of the index, made later, must not hide."""
    file = work / "old.txt"
    time.sleep(1.01 - time.time() % 1)  # a second has just begun
    file.write_text("1st\n")
    git(work, "add", "old.txt")
    file.write_text("2nd\n")
    time.sleep(1.01 - time.time() % 1)
    tree = snapshots.take(str(work))
    assert git(work, "show", f"{tree}:old.txt") == "2nd\n"
