"""Uploads through the page's server (改造 O): who may send what, and what becomes of it."""

from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from minicoder import attachments, session, vision
from minicoder.attachments import MAX_IMAGE
from minicoder.host.engine import engine_env, events_from_messages, load_history
from minicoder.web import app as app_module

from .test_web import ORIGIN, TOKEN, Page, client, home, replies  # noqa: F401 -- fixtures

PNG = vision.number_png("4827")
AUTH = {"authorization": f"Bearer {TOKEN}", "origin": ORIGIN}


@pytest.fixture
def web(home, monkeypatch):  # noqa: F811
    """The child and this process share one home. The model there is known to see."""
    base = home.parent / "home" / ".minicoder"
    monkeypatch.setattr(attachments, "UPLOADS", base / "uploads")
    monkeypatch.setattr(vision, "VISION_FILE", base / "vision.json")
    vision.remember("127.0.0.1 gpt-5.5", True)
    return home


def post(client, session_id, data=PNG, name="a.png", headers=AUTH):  # noqa: F811
    return client.post(f"/api/uploads?session_id={session_id}", content=data, headers={**headers, "x-file-name": name})


def test_upload_send_reload_and_reopen(web, client, replies):  # noqa: F811
    (web / "chart.png").write_bytes(vision.number_png("7315"))
    replies += ["a number", [("read_file", {"file_path": "chart.png"})], "another"]
    with Page(client) as page:
        session_id = page.wait("ready")["session_id"]
        response = post(client, session_id, name="%E6%88%AA%E5%9B%BE.png")
        assert response.status_code == 200
        files = [response.json()]
        assert files[0]["name"] == "截图.png"
        page.send("user_message", text="look", attachments=files)
        page.wait("session_saved")
        page.say("and the chart?")
        (chart,) = next(e for e in page.events if e["type"] == "tool_finished")["attachments"]
        page.wait("session_saved")

        def get(id, session_id=session_id, headers=AUTH):
            return client.get(f"/api/uploads/{id}?session_id={session_id}", headers=headers)

        assert (get(files[0]["id"]).content, get(files[0]["id"]).headers["content-type"]) == (PNG, "image/png")
        assert get(chart["id"]).content == vision.number_png("7315")
        assert get(files[0]["id"], headers={}).status_code == 401
        assert get(files[0]["id"], session_id="other").status_code == 404
        assert get("..%2f..%2fsessions").status_code == 404

        page.open()
        page.request("close_session", session_id=session_id)  # so that it comes back from the disk
        page.open(session_id)
        while not any(e["type"] == "tool_finished" for e in page.events):
            page.receive()
        assert page.events[0]["attachments"] == files
        assert not any(e["type"] == "attachments_read" for e in page.events)  # only a picture
        # rebuilt from the messages it is the same, apart from the details
        rebuilt = events_from_messages(session.read_session(session_id).messages)
        assert (rebuilt[0]["text"], rebuilt[0]["attachments"]) == ("look", files)
        assert next(e for e in rebuilt if e["type"] == "tool_finished")["attachments"] == [chart]
        assert load_history(session_id)[0]["type"] == "turn_started"


def test_the_page_hears_that_a_document_was_read(web, client, replies):  # noqa: F811
    replies += ["ok"]
    with Page(client) as page:
        session_id = page.wait("ready")["session_id"]
        stored = post(client, session_id, b"hello", "a.txt").json()
        page.send("user_message", text="?", attachments=[stored])
        assert page.wait("attachments_read")["attachments"] == [{**stored, "read": "all"}]
        page.wait("session_saved")
    rebuilt = events_from_messages(session.read_session(session_id).messages)
    assert rebuilt[0]["attachments"] == [{**stored, "read": "all"}]


def test_rules_in_the_project_hold_without_a_switch(monkeypatch):
    assert engine_env()["MINICODER_PROJECT_DOC"] == "1"
    monkeypatch.setenv("MINICODER_PROJECT_DOC", "0")
    assert engine_env()["MINICODER_PROJECT_DOC"] == "0"


def test_who_may_upload(web, client, replies):  # noqa: F811
    with Page(client) as page:
        session_id = page.wait("ready")["session_id"]
        assert post(client, session_id, headers={"origin": ORIGIN}).status_code == 401
        for headers in ({"authorization": AUTH["authorization"]}, {**AUTH, "origin": "http://evil.com"}, {**AUTH, "host": "evil.com"}):
            assert post(client, session_id, headers=headers).status_code == 403
        assert post(client, "../x").status_code == 404
        assert not attachments.UPLOADS.exists()


def test_what_may_be_uploaded(web, client, replies, monkeypatch):  # noqa: F811
    with Page(client) as page:
        session_id = page.wait("ready")["session_id"]
        assert post(client, session_id, b"\x7fELF\0", "a.png").status_code == 415
        assert post(client, session_id, PNG + b"\0" * MAX_IMAGE).status_code == 413
        path = post(client, session_id, b"x", "..%2F..%2F..%2Fpwned.txt").json()
        assert path["name"] == "pwned.txt"
        assert [p.name for p in attachments.folder(session_id).iterdir()] == [path["id"]]
        assert client.get(f"/api/uploads/{path['id']}?session_id={session_id}", headers=AUTH).status_code == 404  # no picture
        monkeypatch.setattr(app_module.attachments, "MAX_DOCUMENT", 100)
        assert post(client, session_id, b"x" * 101, "a.txt").status_code == 413


def test_an_uploaded_document_is_read_without_a_question(web, client, replies):  # noqa: F811
    with Page(client) as page:
        ready = page.wait("ready")
        stored = post(client, ready["session_id"], "利润 12%".encode("gb18030"), "a.txt").json()
        mine = str(Path(ready["uploads"]) / stored["id"])
        other = web.parent / "home" / ".minicoder" / "uploads" / "another" / "b.txt"
        other.parent.mkdir()
        other.write_text("x")
        replies += [[("read_file", {"file_path": mine})], "12%", [("read_file", {"file_path": str(other)})], "no"]
        page.send("user_message", text="?", attachments=[stored])
        assert page.wait("tool_finished")["result"] == "1\t利润 12%"
        page.wait("turn_finished")
        page.send("user_message", text="the other")
        assert page.wait("approval_requested")["outside"]
