"""Managing conversations and projects (U6d): rename, pin, archive, delete; take a project off the list."""

import json
import os
import subprocess
from pathlib import Path

import pytest

from minicoder import attachments, checkpoints, session, snapshots
from minicoder.host import engine as engine_module
from minicoder.host import projects, worktrees

from .test_host import Window, home, repo, script, window  # noqa: F401 -- fixtures


def said(session_id, cwd, **fields):
    session.save_session([{"role": "user", "content": f"hello {session_id}"}], "m", session_id, cwd=str(cwd))
    if fields:
        data = json.loads((session.SESSIONS_DIR / f"{session_id}.json").read_text())
        (session.SESSIONS_DIR / f"{session_id}.json").write_text(json.dumps({**data, **fields}))


def stores(session_id):
    """Everything a conversation keeps, in all seven places."""
    return [
        session.SESSIONS_DIR / f"{session_id}.json",
        *(engine_module.LOG_DIR / f"{session_id}{s}" for s in (".jsonl", ".service", ".effort")),
        attachments.folder(session_id),
        checkpoints.session_file(session_id),
        snapshots.FOLDER / session_id,
        worktrees.RECORDS / f"{session_id}.json",
    ]


def fill(session_id, cwd):
    said(session_id, cwd)
    for path in stores(session_id)[1:]:
        if path.suffix in (".json", ".jsonl", ".service", ".effort"):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("{}")
        else:
            (path / "inside").mkdir(parents=True)


# -- the files ------------------------------------------------------------------------------------


def test_delete_takes_everything_of_one_conversation(home, repo):  # noqa: F811
    fill("one", repo)
    fill("two", repo)
    session.delete_session("one")
    assert [p for p in stores("one") if p.exists()] == []
    assert all(p.exists() for p in stores("two"))  # the others stay
    assert (repo / "a.txt").exists()
    with pytest.raises(FileNotFoundError):
        session.delete_session("one")


def test_delete_removes_read_only_snapshot_objects(home, repo):  # noqa: F811
    """git writes its objects read-only; on Windows that made rmtree fail with WinError 5, and the
    conversation stayed listed and could never be deleted (nor any archived one)."""
    import stat

    fill("one", repo)
    obj = snapshots.FOLDER / "one" / "objects" / "80" / "6e96"
    obj.parent.mkdir(parents=True)
    obj.write_bytes(b"blob")
    os.chmod(obj, stat.S_IREAD)
    os.chmod(obj.parent, stat.S_IREAD | stat.S_IEXEC)
    session.delete_session("one")
    assert [p for p in stores("one") if p.exists()] == []


def test_delete_with_missing_ok_cleans_what_is_left(home, repo):  # noqa: F811
    fill("one", repo)
    (session.SESSIONS_DIR / "one.json").unlink()
    session.delete_session("one", missing_ok=True)
    assert [p for p in stores("one") if p.exists()] == []


def test_a_project_is_one_whatever_the_case_of_its_path(home, repo):  # noqa: F811
    if os.name != "nt":
        pytest.skip("paths are case-sensitive here")
    said("one", repo)
    projects.touch(str(repo).upper())
    assert len(projects.list_projects()) == 1
    assert [s["id"] for s in projects.sessions_of(str(repo).lower())] == ["one"]


def test_archived_stays_archived_and_comes_back(home, repo):  # noqa: F811
    said("one", repo)
    session.set_session_archived("one", True)
    session.save_session([{"role": "user", "content": "more"}], "m", "one", cwd=str(repo))  # the engine saves again
    session.set_session_title("one", "Named")
    (found,) = projects.list_projects()
    assert found["sessions"] == [] and [s["id"] for s in found["archived"]] == ["one"]
    session.set_session_archived("one", False)
    (found,) = projects.list_projects()
    assert [s["id"] for s in found["sessions"]] == ["one"] and found["archived"] == []


def test_renaming_pinning_archiving_keep_the_time(home, repo):  # noqa: F811
    said("one", repo, saved_at="2026-12-01 10:00:00")
    session.set_session_title("one", "Named")
    session.set_session_pinned("one", True)
    session.set_session_archived("one", True)
    session.set_session_archived("one", False)
    assert session.read_session("one").saved_at == "2026-12-01 10:00:00"  # its place in the list stays


def test_pinned_first_in_its_project(home, repo):  # noqa: F811
    said("session_1", repo, saved_at="2026-12-01 10:00:00")
    said("session_2", repo, saved_at="2026-12-02 10:00:00")
    said("session_3", repo, saved_at="2026-12-03 10:00:00")
    assert [s["id"] for s in projects.list_projects()[0]["sessions"]] == ["session_3", "session_2", "session_1"]
    session.set_session_pinned("session_1", True)
    assert [s["id"] for s in projects.list_projects()[0]["sessions"]] == ["session_1", "session_3", "session_2"]


def test_a_branch_knows_that_its_origin_is_gone(home, repo):  # noqa: F811
    said("origin", repo)
    said("branch", repo, forked_from={"session_id": "origin", "messages": 1, "title": "Origin"})
    (record,) = [s for s in session.list_sessions(limit=None) if s["id"] == "branch"]
    assert "gone" not in record["forked_from"]
    session.delete_session("origin")
    (record,) = session.list_sessions(limit=None)
    assert record["forked_from"] == {"session_id": "origin", "messages": 1, "title": "Origin", "gone": True}


def test_a_project_comes_back(home, repo):  # noqa: F811
    said("one", repo)
    projects.touch(str(repo))
    projects.remove(str(repo))
    assert projects.list_projects() == []
    projects.restore(str(repo))
    assert [s["id"] for s in projects.list_projects()[0]["sessions"]] == ["one"]


# -- through the pipe -------------------------------------------------------------------------------


def saved(window, text):  # noqa: F811
    s = window.open()
    window.send("user_message", session_id=s, text=text)
    window.wait(s, "session_saved")
    return s


def listed(window):  # noqa: F811
    (project,) = window.ask("projects")
    return [s["id"] for s in project["sessions"]], [s["id"] for s in project["archived"]]


def test_rename_pin_archive_hold_after_a_restart(home, repo, script):  # noqa: F811
    script |= {"one": ["1"], "two": ["2"]}
    first = Window(repo)
    try:
        a, b = saved(first, "one"), saved(first, "two")
        first.ask("rename_session", session_id=a, title="Renamed")
        first.ask("pin_session", session_id=a, pinned=True)
        first.ask("archive_session", session_id=b, archived=True)
        assert listed(first) == ([a], [b])
    finally:
        first.proc.stdin.close()
        first.proc.wait(20)
        first.proc.stdout.close()
    again = Window(repo)
    try:
        (project,) = again.ask("projects")
        assert [(s["id"], s.get("title"), s.get("pinned")) for s in project["sessions"]] == [(a, "Renamed", True)]
        assert [s["id"] for s in project["archived"]] == [b]
        again.ask("archive_session", session_id=b, archived=False)
        assert set(listed(again)[0]) == {a, b}
    finally:
        again.proc.stdin.close()
        again.proc.wait(20)
        again.proc.stdout.close()


def test_what_runs_is_neither_archived_nor_deleted(window, script, repo):  # noqa: F811
    outside = repo.parent / "outside.txt"
    outside.write_text("hi")
    script["slow"] = [[("read_file", {"file_path": str(outside)})]]
    s = window.open()
    window.send("user_message", session_id=s, text="slow")
    window.wait(s, "approval_requested")
    for method, fields in (("archive_session", {"archived": True}), ("delete_session", {})):
        with pytest.raises(ValueError, match="running"):
            window.ask(method, session_id=s, **fields)
    assert window.ask("delete_preview", session_id=s) == {"running": True, "worktree": None}
    window.send("interrupt", session_id=s)
    window.wait(s, "turn_finished")


def test_delete_an_open_conversation(window, script, home):  # noqa: F811
    script |= {"one": ["1"], "two": ["2"]}
    a, b = saved(window, "one"), saved(window, "two")
    window.ask("delete_session", session_id=a)
    window.until(lambda: a in window.closed)
    assert listed(window) == ([b], [])
    assert not (session.SESSIONS_DIR / f"{a}.json").exists() and not (engine_module.LOG_DIR / f"{a}.jsonl").exists()
    assert (session.SESSIONS_DIR / f"{b}.json").exists()


def test_a_copy_with_work_is_the_users_to_decide_on(window, script):  # noqa: F811
    script |= {"one": ["1"], "two": ["2"]}
    a = window.open(worktree=True)
    window.send("user_message", session_id=a, text="one")
    window.wait(a, "session_saved")
    copy = window.ask("worktree", session_id=a)
    (Path(copy["path"]) / "new.txt").write_text("work")
    assert window.ask("delete_preview", session_id=a)["worktree"]["uncommitted"] == 1
    with pytest.raises(ValueError, match="has work"):
        window.ask("delete_session", session_id=a)
    window.ask("delete_session", session_id=a, worktree="keep")
    assert os.path.isdir(copy["path"])  # the copy and its branch are there
    assert subprocess.run(["git", "-C", copy["repo"], "rev-parse", "--verify", copy["branch"]], check=False, capture_output=True).returncode == 0
    assert not (session.SESSIONS_DIR / f"{a}.json").exists()

    b = window.open(worktree=True)
    window.send("user_message", session_id=b, text="two")
    window.wait(b, "session_saved")
    other = window.ask("worktree", session_id=b)
    (Path(other["path"]) / "new.txt").write_text("work")
    window.ask("delete_session", session_id=b, worktree="remove")
    assert not os.path.isdir(other["path"])


def test_take_a_project_off_the_list_with_or_without_its_conversations(window, script, repo):  # noqa: F811
    script |= {"one": ["1"], "two": ["2"]}
    a = saved(window, "one")
    window.ask("close_session", session_id=a)
    window.until(lambda: a in window.closed)
    assert window.ask("project_preview", path=str(repo)) == {"sessions": 1, "running": False, "unsaved": 0}
    window.ask("remove_project", path=str(repo))
    assert window.ask("projects") == []
    window.ask("restore_project", path=str(repo))
    assert listed(window) == ([a], [])

    b = saved(window, "two")
    window.ask("archive_session", session_id=a, archived=True)
    window.ask("remove_project", path=str(repo), delete_sessions=True)
    window.until(lambda: b in window.closed)
    assert window.ask("projects") == []
    assert not any(session.SESSIONS_DIR.glob("*.json"))
    assert (repo / "a.txt").read_text() == "one\n"  # the folder stays as it was
