"""Projects (改造 P): opening folders in the window, conversations by folder."""

import json
import os
import shutil
from pathlib import Path

import pytest

from minicoder import session
from minicoder.host import projects

from .test_host import home, repo, script, window  # noqa: F401 -- fixtures

needs_symlinks = pytest.mark.skipif(os.name == "nt", reason="creating symlinks needs a privilege on Windows")


@pytest.fixture
def shop(home):  # noqa: F811
    """A second project, next to the one the Host started in."""
    folder = home / "shop"
    folder.mkdir()
    (folder / "price.txt").write_text("42")
    return folder


def open_project(window, folder, session_id=None):  # noqa: F811
    """As the window does it: the folder was chosen in the system's dialog. Returns the ready event."""
    if session_id is None:
        window.ask("add_project", path=str(folder))
    else:
        window.logs.pop(session_id, None)  # before: what it sends again may come before the answer
    opened = window.ask("open_session", session_id=session_id, project=str(folder))["session_id"]
    return window.wait(opened, "ready")


def say(window, session_id, text, nth=0):  # noqa: F811
    window.send("user_message", session_id=session_id, text=text)
    return window.wait(session_id, "turn_finished", nth)


# -- in the window's place ------------------------------------------------------------


def test_a_conversation_works_in_the_folder_that_was_opened(window, script, repo, shop):  # noqa: F811
    script["go"] = [[("read_file", {"file_path": "price.txt"})], [("write_file", {"file_path": "new.txt", "content": "x"})],
                    [("read_file", {"file_path": str(repo / "a.txt")})], "done"]
    ready = open_project(window, shop)
    assert ready["cwd"] == str(shop.resolve())
    s = ready["session_id"]
    window.send("user_message", session_id=s, text="go")
    # writing inside shop needs no approval in review mode; reading the first project (now outside) does
    request = window.wait(s, "approval_requested", 0)
    assert request["arguments"]["file_path"] == str(repo / "a.txt")
    window.send("approval_response", session_id=s, request_id=request["request_id"], decision="once")
    assert window.wait(s, "turn_finished")["status"] == "done"
    results = [e["result"] for e in window.logs[s] if e["type"] == "tool_finished"]
    assert "42" in results[0]
    assert (shop / "new.txt").read_text() == "x" and not (repo / "new.txt").exists()
    assert [c["path"] for c in window.ask("changes", session_id=s)] == [str(shop.resolve() / "new.txt")]


def test_conversations_stay_with_their_project(window, script, repo, shop):  # noqa: F811
    script |= {"one": ["first"], "two": ["second"]}
    first = window.open()
    say(window, first, "one")
    window.wait(first, "session_saved")
    second = open_project(window, shop)["session_id"]
    say(window, second, "two")
    window.wait(second, "session_saved")
    assert {p["name"]: [s["id"] for s in p["sessions"]] for p in window.ask("projects")} == {"shop": [second], "cart": [first]}
    # the folder comes from the session, not from what the window sends with it
    assert open_project(window, shop, session_id=first)["cwd"] == str(repo)


def test_a_folder_that_cannot_be_opened_leaves_the_others(window, script, repo, shop):  # noqa: F811
    script |= {"one": ["first"], "go": ["still here"]}
    gone = open_project(window, shop)["session_id"]
    say(window, gone, "one")
    window.wait(gone, "session_saved")
    here = window.open()
    window.ask("close_session", session_id=gone)  # while it is open it can still be read
    shutil.rmtree(shop)
    for command in ({"project": str(shop)}, {"project": "relative"}, {"project": str(Path(__file__))}, {"project": 5},
                    {"project": "a\0b"}, {"session_id": gone}):
        with pytest.raises(ValueError):
            window.ask("open_session", **command)
    say(window, here, "go")
    assert [e["text"] for e in window.logs[here] if e["type"] in ("turn_started", "text_delta")] == ["go", "still here"]
    missing = next(p for p in window.ask("projects") if p["name"] == "shop")
    assert not missing["exists"] and [s["id"] for s in missing["sessions"]] == [gone]


def test_a_removed_project_comes_back_when_it_is_opened(window, script, repo, shop):  # noqa: F811
    script["one"] = ["first"]
    saved = open_project(window, shop)["session_id"]
    say(window, saved, "one")
    window.wait(saved, "session_saved")
    window.open()  # somewhere else
    window.ask("close_session", session_id=saved)
    window.ask("remove_project", path=str(shop.resolve()))
    assert [p["name"] for p in window.ask("projects")] == ["cart"]
    assert shop.exists() and session.read_session(saved)  # nothing is deleted
    window.ask("add_project", path=str(shop))  # chosen again in the system's dialog
    assert sorted((p["name"], len(p["sessions"])) for p in window.ask("projects")) == [("cart", 0), ("shop", 1)]  # nothing was said in the other one


# -- the list ----------------------------------------------------------------------------


def _save(folder, number, saved_at):
    path = session.SESSIONS_DIR / f"session_{number}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {"id": path.stem, "model": "m", "messages": [{"role": "user", "content": "hi"}], "saved_at": saved_at}
    path.write_text(json.dumps(data | ({"cwd": str(folder)} if folder else {})))


def test_folders_with_conversations_are_projects_already(home):  # noqa: F811
    base = home.resolve()
    (base / "work").mkdir()
    for name in ("x/app", "y/app", "lib"):
        (base / name).mkdir(parents=True)
    _save(base / "x" / "app", 1, "2026-01-01 00:00:00")
    _save(base / "lib", 2, "2026-01-03 00:00:00")
    _save(base / "y" / "app", 3, "2026-01-02 00:00:00")
    _save(base / "x" / "app", 4, "2026-01-04 00:00:00")
    _save(None, 5, "2026-01-05 00:00:00")  # from an old version, without a folder
    _save(base / "undated", 6, None)
    found = projects.list_projects(str(base / "work"))
    assert [(p["name"], len(p["sessions"])) for p in found][:3] == [("x/app", 2), ("lib", 1), ("y/app", 1)]
    assert {p["name"] for p in found[3:]} == {"work", "undated"}
    assert [s["saved_at"][:10] for s in found[0]["sessions"]] == ["2026-01-04", "2026-01-01"]


@needs_symlinks
def test_a_link_and_its_target_are_one_project(home, shop):  # noqa: F811
    (home / "link").symlink_to(shop)
    assert projects.resolve_folder(str(home / "link")) == str(shop.resolve())
    _save(home / "link", 1, "2026-01-01 00:00:00")
    _save(shop, 2, "2026-01-02 00:00:00")
    assert [p["name"] for p in projects.list_projects(str(shop.resolve()))] == ["shop"]


@pytest.mark.parametrize("content", ["{ nope", "[]", '{"/x": 5, "/y": {"used": 1}}'])
def test_a_damaged_list_is_started_again(home, content):  # noqa: F811
    projects.PROJECTS_FILE.parent.mkdir(parents=True, exist_ok=True)
    projects.PROJECTS_FILE.write_text(content)
    current = str(home.resolve())
    assert [p["path"] for p in projects.list_projects(current)] == [current]
    projects.touch(current)
    assert list(json.loads(projects.PROJECTS_FILE.read_text())) == [current]
