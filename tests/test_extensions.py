"""MCP servers and skills on the settings page (U6e-1): two levels of configuration, switches, status, trust."""

import json
import subprocess
import sys

import pytest

from minicoder import mcp, skills, trust
from minicoder.host import mcp_config, settings

from .test_host import Window, home, repo, script  # noqa: F401 -- fixtures
from .test_mcp import FAKE_SERVER


@pytest.fixture
def server(tmp_path):
    path = tmp_path / "fake_server.py"
    path.write_text(FAKE_SERVER, encoding="utf-8")
    return {"command": sys.executable, "args": [str(path)]}


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(mcp, "CONFIG_FILE", tmp_path / "user-mcp.json")
    yield
    for client in mcp._live_clients:
        client.close()
    mcp._live_clients.clear()


def project(tmp_path, servers):
    folder = tmp_path / "proj"
    folder.mkdir(exist_ok=True)
    subprocess.run(["git", "init", "-q", str(folder)], check=True)
    (folder / ".mcp.json").write_text(json.dumps({"mcpServers": servers}))
    return folder


# -- the engine ---------------------------------------------------------------------------------------


def test_a_project_server_starts_only_once_agreed_to(tmp_path, server):
    folder = project(tmp_path, {"fake": server})
    tools, status = mcp.load_servers(str(folder))
    assert tools == [] and [(s["name"], s["source"], s["status"]) for s in status] == [("fake", "project", "untrusted")]
    trust.remember(folder / ".mcp.json")
    tools, status = mcp.load_servers(str(folder))
    assert status[0]["status"] == "connected" and "mcp__fake__echo" in [t.name for t in tools]
    (folder / ".mcp.json").write_text(json.dumps({"mcpServers": {"fake": {**server, "args": [*server["args"], "--changed"]}}}))
    assert mcp.load_servers(str(folder))[1][0]["status"] == "untrusted"  # changed: agreed to again


def test_the_project_wins_and_switches_hold(tmp_path, server):
    mcp.CONFIG_FILE.write_text(json.dumps({"mcpServers": {
        "fake": {"command": "not-a-real-binary-xyz"},
        "off": {**server, "enabled": False},
        "some": {**server, "disabled_tools": ["crash", "stall"], "alwaysLoad": True},
    }}))
    folder = project(tmp_path, {"fake": server})
    trust.remember(folder / ".mcp.json")
    tools, status = mcp.load_servers(str(folder))
    found = {s["name"]: s for s in status}
    assert found["fake"]["source"] == "project" and found["fake"]["status"] == "connected"
    assert found["off"]["status"] == "disabled" and found["off"]["tools"] == []
    names = [t.name for t in tools]
    assert "mcp__some__echo" in names and "mcp__some__crash" not in names and "mcp__off__echo" not in names
    assert {t["name"]: t["enabled"] for t in found["some"]["tools"]}["crash"] is False
    assert all(t["tokens"] > 0 for t in found["some"]["tools"]) and found["some"]["always_load"] is True
    assert next(t for t in tools if t.name == "mcp__some__echo").always_load is True


def test_why_a_server_failed_is_said(tmp_path):
    mcp.CONFIG_FILE.write_text(json.dumps({"mcpServers": {"ghost": {"command": "not-a-real-binary-xyz"}, "empty": {}}}))
    found = {s["name"]: s for s in mcp.load_servers(None)[1]}
    assert found["ghost"]["status"] == "failed" and "not-a-real-binary-xyz" in found["ghost"]["error"]
    assert found["empty"]["error"] == "a server needs a command or a url"
    with pytest.raises(ValueError, match="did not start"):
        mcp.reconnect("ghost")


# -- the settings page ----------------------------------------------------------------------------------


def test_paste_what_other_programs_write(server):
    assert mcp_config.paste(json.dumps({"mcpServers": {"a": server}})) == ["a"]
    assert mcp_config.paste(json.dumps({"b": {"url": "https://example.com/mcp", "headers": {"Authorization": "Bearer x"}}})) == ["b"]
    with pytest.raises(ValueError, match="already"):
        mcp_config.paste(json.dumps({"a": server}))
    with pytest.raises(ValueError, match="needs a name"):
        mcp_config.paste(json.dumps(server))
    with pytest.raises(ValueError, match="either a command or a url"):
        mcp_config.paste(json.dumps({"c": {"command": "x", "url": "https://x"}}))
    assert list(json.loads(mcp.CONFIG_FILE.read_text())["mcpServers"]) == ["a", "b"]


def test_switches_keep_the_file_short(server):
    mcp.CONFIG_FILE.write_text(json.dumps({"other": "kept", "mcpServers": {"a": server}}))
    mcp_config.change("a", enabled=False, disabled_tools=["crash"])
    assert json.loads(mcp.CONFIG_FILE.read_text())["mcpServers"]["a"] == {**server, "enabled": False, "disabled_tools": ["crash"]}
    mcp_config.change("a", enabled=True, disabled_tools=[])
    data = json.loads(mcp.CONFIG_FILE.read_text())
    assert data == {"other": "kept", "mcpServers": {"a": server}}
    mcp_config.save("renamed", {"url": "https://example.com/mcp"}, old_name="a")
    assert list(json.loads(mcp.CONFIG_FILE.read_text())["mcpServers"]) == ["renamed"]
    mcp_config.remove("renamed")
    assert json.loads(mcp.CONFIG_FILE.read_text())["mcpServers"] == {}


# -- skills -------------------------------------------------------------------------------------------------


def skill(folder, name, text="does it"):
    (folder / name).mkdir(parents=True)
    (folder / name / "SKILL.md").write_text(f"---\nname: {name}\ndescription: {text}\n---\nBody of {name}.\n")


def test_skills_of_the_open_standard_and_their_order(tmp_path):
    folder = project(tmp_path, {})
    skill(skills.USER_AGENTS_DIR, "shared", "from agents")
    skill(skills.USER_AGENTS_DIR, "both", "user agents")
    skill(skills.USER_SKILLS_DIR, "both", "user minicoder")
    skill(folder / ".agents" / "skills", "local", "project agents")
    skill(folder / ".agents" / "skills", "both", "project agents")
    found = skills.SkillLoader(str(folder))
    assert found.find("shared").source == "user"
    assert found.find("local").source == "project"
    assert found.find("both").description == "project agents"
    skill(folder / ".minicoder" / "skills", "both", "project minicoder")
    assert skills.SkillLoader(str(folder)).find("both").description == "project minicoder"


def test_a_skill_that_is_off_is_not_there(tmp_path):
    skill(skills.USER_SKILLS_DIR, "tidy", "tidy up")
    skill(skills.USER_SKILLS_DIR, "keep", "keep it")
    found = skills.SkillLoader(str(tmp_path), disabled=["tidy"])
    assert "tidy" not in found.catalog() and "keep" in found.catalog()
    assert found.load("tidy").startswith("Error: unknown skill") and found.called("/tidy now") is None
    assert set(found.all) == {"tidy", "keep"}


def test_skills_that_are_off_reach_the_engine(monkeypatch):
    monkeypatch.delenv("MINICODER_DISABLED_SKILLS", raising=False)
    settings.save({"disabled_skills": ["tidy", "commit", "tidy"]})
    assert settings.read()["disabled_skills"] == ["commit", "tidy"]
    assert settings.environment()["MINICODER_DISABLED_SKILLS"] == "commit,tidy"
    with pytest.raises(ValueError):
        settings.save({"disabled_skills": ["a,b"]})


# -- through the pipe ---------------------------------------------------------------------------------------


def test_the_window_sees_what_the_engine_made_of_a_server(home, repo, script, server):  # noqa: F811
    window = Window(repo)
    try:
        window.ask("paste_mcp", text=json.dumps({"mcpServers": {"fake": server, "ghost": {"command": "not-a-real-binary-xyz"}}}))
        s = window.open()
        servers = {m["name"]: m for m in window.find(s, "ready")["mcp"]}
        assert servers["fake"]["status"] == "connected" and len(servers["fake"]["tools"]) == 4
        assert servers["ghost"]["status"] == "failed"
        window.ask("change_mcp_server", name="fake", enabled=False)  # the open conversation starts again, with a new log
        window.until(lambda: {m["name"]: m["status"] for m in (window.find(s, "ready") or {}).get("mcp", [])}.get("fake") == "disabled")
        config = window.ask("mcp_config", project=str(repo))
        assert set(config["user"]["servers"]) == {"fake", "ghost"} and config["project"] is None

        made = window.ask("new_skill", name="my-way")
        assert made["path"].endswith("my-way/SKILL.md")
        listed = {x["name"]: x for x in window.ask("skills", session_id=s, all=True)}
        assert listed["my-way"]["source"] == "user" and listed["my-way"]["enabled"]
        window.ask("set_skill", name="my-way", enabled=False)
        assert {x["name"]: x["enabled"] for x in window.ask("skills", session_id=s, all=True)}["my-way"] is False
        assert "my-way" not in [x["name"] for x in window.ask("skills", session_id=s)]
        window.ask("delete_skill", name="my-way")
        with pytest.raises(ValueError, match="not one of your own"):
            window.ask("delete_skill", name="my-way")
    finally:
        window.proc.stdin.close()
        window.proc.wait(20)
        window.proc.stdout.close()
