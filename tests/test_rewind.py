"""Taking back a message and all that has come of it: in the conversation, and in the files."""

import json

import pytest

from minicoder import checkpoints, snapshots
from minicoder.demo import ScriptedLLM
from minicoder.host import files
from minicoder.llm import LLMResponse
from minicoder.snapshots import Turns

from .test_host import edit, home, repo, script, window  # noqa: F401 -- fixtures
from .test_snapshots import agent, bash, everything, work, write  # noqa: F401 -- fixtures


def go(made, text, *script):  # noqa: F811
    made.llm._turns = [*script, LLMResponse(content="done")]
    made.chat(text)


def names(plan, folder):
    return {f["path"].removeprefix(f"{folder}/"): (f["add"], f["del"]) for f in plan["files"]}


def test_several_turns_with_quiet_ones_between(work):  # noqa: F811
    made = agent(work, bash("echo 1 > old.txt"))  # "go"
    first, after_first = everything(work), len(made.messages)
    go(made, "only talk")
    go(made, "two", write(work / "src" / "a.py", "x\ny\n"), bash("echo 2 >> old.txt; echo n > new.txt"))
    go(made, "talk again")
    go(made, "three", bash("echo 3 >> old.txt; rm new.txt"))
    go(made, "and again")
    assert names(made.rewind(1, "and again", preview=True), work) == {}
    assert names(made.rewind(2, "three", preview=True), work) == {"old.txt": (0, 1), "new.txt": (1, 0)}
    # made by one turn and removed by the next: nothing is left to do for it
    assert names(made.rewind(5, "only talk", preview=True), work) == {"old.txt": (0, 2), "src/a.py": (1, 2)}
    made.turns = Turns("s", str(work))  # after a restart
    made.rewind(5, "only talk")
    assert everything(work) == first and len(made.messages) == after_first
    assert names(made.rewind(1, "go", preview=True), work) == {"old.txt": (1, 1)}
    go(made, "more")
    made.rewind(2, "go")
    assert made.messages == [] and (work / "old.txt").read_text() == "old\n" and checkpoints.pending() == 0


def test_the_files_can_stay(work):  # noqa: F811
    made = agent(work, bash("echo 1 > old.txt"))
    go(made, "two", bash("echo 2 > old.txt"))
    go(made, "talk")
    made.rewind(2, "two", files=False)
    assert (work / "old.txt").read_text() == "2\n" and not any(m.get("content") == "two" for m in made.messages)
    plan = made.rewind(1, "go", preview=True)  # this one is not as that turn has left it
    assert plan["files"] == [] and plan["kept"] == [str(work / "old.txt")]


def test_what_the_user_has_changed_stays(work):  # noqa: F811
    made = agent(work, bash("echo 1 > old.txt; echo 1 > src/a.py"))
    (work / "old.txt").write_text("mine\n")
    plan = made.rewind(1, "go", preview=True)
    assert names(plan, work) == {"src/a.py": (1, 1)} and plan["kept"] == [str(work / "old.txt")]
    assert made.rewind(1, "go")["kept"] == plan["kept"] and (work / "old.txt").read_text() == "mine\n"


def test_nothing_is_guessed(work):  # noqa: F811
    made = agent(work, bash("echo 1 > old.txt"))
    with pytest.raises(ValueError, match="not as expected"):
        made.rewind(1, "something else")
    with pytest.raises(ValueError, match="summary"):
        made.rewind(2, "go")
    file = made.turns.folder / "turns.json"
    file.write_text(json.dumps([{k: v for k, v in t.items() if k != "quiet"} for t in json.loads(file.read_text())]))  # by an older version
    assert made.rewind(1, "go", preview=True)["known"] is False
    made.rewind(1, "go")
    assert (work / "old.txt").read_text() == "1\n" and made.messages == []


def test_undoing_only_the_files_of_a_turn_makes_it_a_quiet_one(work):  # noqa: F811
    made = agent(work, bash("echo 1 > old.txt"))
    go(made, "two", bash("echo 2 > old.txt"))
    made.undo_turn()
    assert names(made.rewind(1, "two", preview=True), work) == {}
    assert names(made.rewind(2, "go", preview=True), work) == {"old.txt": (1, 1)}


def test_the_task_list_is_as_it_was(work, monkeypatch):  # noqa: F811
    from minicoder import Agent
    from minicoder.llm import ToolCall
    from minicoder.tools.todo import TodoWriteTool

    def todo(text):
        return LLMResponse(tool_calls=[ToolCall(id="t", name="todo_write", arguments={"tasks": [{"content": text, "status": "pending"}]})])

    made = Agent(llm=ScriptedLLM([]), tools=[TodoWriteTool()])
    go(made, "one", todo("a"))
    go(made, "two", todo("b"))
    made.rewind(1, "two")
    assert [t["content"] for t in made._todo._tasks] == ["a"]
    made.rewind(1, "one")
    assert made._todo._tasks == []


def test_through_the_host_and_after_opening_it_again(window, script, repo):  # noqa: F811
    script |= {"one": [edit("two")], "more": ["said"]}
    s = window.open()
    window.send("user_message", session_id=s, text="one")
    window.allow(s)
    window.wait(s, "session_saved")
    window.send("user_message", session_id=s, text="more")
    window.wait(s, "session_saved", 1)
    window.send("rewind", session_id=s, turns=2, text="one", preview=True)
    plan = window.wait(s, "rewind_planned")
    assert [(f["add"], f["del"]) for f in plan["files"]] == [(1, 1)] and (repo / "a.txt").read_text() == "two\n"
    window.send("rewind", session_id=s, turns=1, text="more")
    window.wait(s, "session_saved", 2)
    assert (repo / "a.txt").read_text() == "two\n"
    window.send("rewind", session_id=s, turns=1, text="one")
    window.wait(s, "session_saved", 3)
    assert (repo / "a.txt").read_text() == "one\n"
    window.ask("close_session", session_id=s)
    window.until(lambda: s in window.closed)
    window.ask("open_session", session_id=s)
    window.until(lambda: window.find(s, "ready"))
    assert window.find(s, "ready")["messages"] == 0
    assert [e["turns"] for e in window.logs[s] if e["type"] == "rewound"] == [1, 1]  # so the page shows no turn either


def test_pictures_for_a_reply(tmp_path, monkeypatch):
    project, uploads = tmp_path / "p", tmp_path / "u"
    project.mkdir()
    uploads.mkdir()
    png = b"\x89PNG\r\n\x1a\n..."
    (project / "a.png").write_bytes(png)
    (project / "b.svg").write_text("<svg/>")
    (project / "fake.png").write_text("text")
    (tmp_path / "secret.png").write_bytes(png)
    (project / "link.png").symlink_to(tmp_path / "secret.png")
    name = "0123456789abcdef0123.png"
    (uploads / name).write_bytes(png)
    assert files.picture(str(project), "a.png", uploads) == ("image/png", png)
    assert files.picture(str(project), "b.svg", uploads)[0] == "image/svg+xml"
    assert files.picture(str(project), name, uploads)[1] == png
    for bad in ("../secret.png", str(tmp_path / "secret.png"), "link.png", "fake.png", "none.png"):
        with pytest.raises(ValueError):
            files.picture(str(project), bad, uploads)


def test_the_list_of_turns_has_an_end(work, monkeypatch):  # noqa: F811
    monkeypatch.setattr(snapshots, "MAX_TURNS", 2)
    made = agent(work, bash("echo 1 > old.txt"))
    for n in (2, 3):
        go(made, f"{n}", bash(f"echo {n} > old.txt"))
    assert made.rewind(2, "2", preview=True)["known"] and not made.rewind(3, "go", preview=True)["known"]
