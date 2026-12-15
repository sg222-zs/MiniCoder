"""Projects (改造 P): opening folders on the page, conversations by folder."""

import json
import os
import shutil
from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from minicoder import session
from minicoder.web import projects

from .test_web import TOKEN, Page, client, home, replies  # noqa: F401 -- fixtures

AUTH = {"authorization": f"Bearer {TOKEN}"}
needs_symlinks = pytest.mark.skipif(os.name == "nt", reason="creating symlinks needs a privilege on Windows")


@pytest.fixture
def shop(home):  # noqa: F811
    """A second project, next to the directory the server started in."""
    folder = home.parent / "shop"
    folder.mkdir()
    (folder / "price.txt").write_text("42")
    return folder


def listed(client):  # noqa: F811
    return client.get("/api/projects", headers=AUTH).json()


def open_project(page, folder, session_id=None):
    """Switch, and return the ready event of the new engine."""
    stream = page.stream
    page.send("open_session", session_id=session_id, project=str(folder))
    while page.stream == stream:
        page.receive()
    return page.wait("ready")


# -- in the browser's place ------------------------------------------------------------


def test_a_conversation_works_in_the_folder_that_was_opened(client, replies, home, shop):  # noqa: F811
    read = [("read_file", {"file_path": "price.txt"})]
    edit = [("write_file", {"file_path": "new.txt", "content": "x"})]
    back = [("read_file", {"file_path": str(home / "a.txt")})]
    (home / "a.txt").write_text("in the first project")
    replies += [read, edit, back, "done"]
    with Page(client) as page:
        assert page.wait("ready")["cwd"] == str(home.resolve())
        assert open_project(page, shop)["cwd"] == str(shop.resolve())
        page.send("user_message", text="go")
        for path in ("new.txt", str(home / "a.txt")):  # the first project is now outside
            request = page.wait("approval_requested")
            assert request["arguments"]["file_path"] == path
            page.send("approval_response", request_id=request["request_id"], decision="once")
        assert page.wait("turn_finished")["status"] == "done"
        session_id = page.wait("session_saved")["session_id"]
    results = [e["result"] for e in page.events if e["type"] == "tool_finished"]
    assert "42" in results[0]
    assert (shop / "new.txt").read_text() == "x" and not (home / "new.txt").exists()
    changes = client.get("/api/changes", params={"session_id": session_id}, headers=AUTH).json()
    assert [c["path"] for c in changes] == [str(shop.resolve() / "new.txt")]


def test_conversations_stay_with_their_project(client, replies, home, shop):  # noqa: F811
    replies += ["first", "second", "third"]
    with Page(client) as page:
        page.say("one")
        first = page.wait("session_saved")["session_id"]
        open_project(page, shop)
        page.say("two")
        second = page.wait("session_saved")["session_id"]
        assert {p["name"]: [s["id"] for s in p["sessions"]] for p in listed(client)} == {"shop": [second], "work": [first]}
        # the folder comes from the session, not from what the page sends with it
        assert open_project(page, shop, session_id=first)["cwd"] == str(home.resolve())
        # and a new conversation stays where we are, if the page names no folder
        stream = page.stream
        page.send("open_session", session_id=None)
        while page.stream == stream:
            page.receive()
        assert page.wait("ready")["cwd"] == str(home.resolve())


def test_a_folder_that_cannot_be_opened_leaves_the_current_conversation(client, replies, home, shop):  # noqa: F811
    replies += ["first", "still here"]
    with Page(client) as page:
        open_project(page, shop)
        page.say("one")
        gone = page.wait("session_saved")["session_id"]
        open_project(page, home)
        shutil.rmtree(shop)
        for command in ({"project": str(shop)}, {"project": "relative"}, {"project": str(Path(__file__))}, {"project": 5},
                        {"project": "a\0b"}, {"session_id": gone}):
            page.send("open_session", **command)
            while page.receive()["type"] != "problem":
                pass
        page.say("go")
        assert page.texts() == ["go", "still here"]
    missing = next(p for p in listed(client) if p["name"] == "shop")
    assert not missing["exists"] and [s["id"] for s in missing["sessions"]] == [gone]


def test_a_removed_project_comes_back_when_it_is_opened(client, replies, home, shop):  # noqa: F811
    replies += ["first"]
    with Page(client) as page:
        open_project(page, shop)
        page.say("one")
        saved = page.wait("session_saved")["session_id"]
        open_project(page, home)
        assert client.delete("/api/projects", params={"path": str(shop.resolve())}, headers=AUTH).status_code == 200
        assert [p["name"] for p in listed(client)] == ["work"]
        assert shop.exists() and session.read_session(saved)  # nothing is deleted
        open_project(page, shop)
        assert [(p["name"], len(p["sessions"])) for p in listed(client)] == [("shop", 1), ("work", 0)]


def test_walking_to_a_folder(client, home, shop):  # noqa: F811
    for name in ("b", "A", ".hidden"):
        (shop / name).mkdir()
    found = client.get("/api/folders", params={"path": str(shop)}, headers=AUTH).json()
    assert found == {"path": str(shop.resolve()), "parent": str(shop.resolve().parent), "folders": ["A", "b"],
                     "contains_home": False}  # price.txt is there too, but only folders are named
    (home.parent / "home").mkdir(exist_ok=True)
    assert client.get("/api/folders", headers=AUTH).json()["path"] == str((home.parent / "home").resolve())
    for path in (home.parent, home.parent / "home"):
        assert client.get("/api/folders", params={"path": str(path)}, headers=AUTH).json()["contains_home"]
    for bad in (str(shop / "missing"), str(shop / "price.txt"), "relative", "~nobody-has-this-name", "a\0b"):
        assert client.get("/api/folders", params={"path": bad}, headers=AUTH).status_code == 404


# -- the list ----------------------------------------------------------------------------


def _save(folder, number, saved_at):
    path = session.SESSIONS_DIR / f"session_{number}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {"id": path.stem, "model": "m", "messages": [{"role": "user", "content": "hi"}], "saved_at": saved_at}
    path.write_text(json.dumps(data | ({"cwd": str(folder)} if folder else {})))


def test_folders_with_conversations_are_projects_already(home):  # noqa: F811
    base = home.parent.resolve()
    for name in ("x/app", "y/app", "lib"):
        (base / name).mkdir(parents=True)
    _save(base / "x" / "app", 1, "2026-01-01 00:00:00")
    _save(base / "lib", 2, "2026-01-03 00:00:00")
    _save(base / "y" / "app", 3, "2026-01-02 00:00:00")
    _save(base / "x" / "app", 4, "2026-01-04 00:00:00")
    _save(None, 5, "2026-01-05 00:00:00")  # from an old version, without a folder
    _save(base / "undated", 6, None)
    found = projects.list_projects(str(home.resolve()))
    assert [(p["name"], len(p["sessions"])) for p in found][:3] == [("x/app", 2), ("lib", 1), ("y/app", 1)]
    assert {p["name"] for p in found[3:]} == {"work", "undated"}
    assert [s["saved_at"][:10] for s in found[0]["sessions"]] == ["2026-01-04", "2026-01-01"]


@needs_symlinks
def test_a_link_and_its_target_are_one_project(home, shop):  # noqa: F811
    (home.parent / "link").symlink_to(shop)
    assert projects.resolve_folder(str(home.parent / "link")) == str(shop.resolve())
    _save(home.parent / "link", 1, "2026-01-01 00:00:00")
    _save(shop, 2, "2026-01-02 00:00:00")
    assert [p["name"] for p in projects.list_projects(str(shop.resolve()))] == ["shop"]


@pytest.mark.parametrize("content", ["{ nope", "[]", '{"/x": 5, "/y": {"used": 1}}'])
def test_a_damaged_list_is_started_again(home, content):  # noqa: F811
    projects.PROJECTS_FILE.parent.mkdir(parents=True)
    projects.PROJECTS_FILE.write_text(content)
    current = str(home.resolve())
    assert [p["path"] for p in projects.list_projects(current)] == [current]
    projects.touch(current)
    assert list(json.loads(projects.PROJECTS_FILE.read_text())) == [current]
