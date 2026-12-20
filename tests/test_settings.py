"""What the settings page can change, and what the window adds to the pipe (改造 R)."""

import json
import os
import re
import stat
import time
from pathlib import Path

import pytest

from minicoder import permissions, project_doc
from minicoder.config import Config
from minicoder.host import pipe, providers, settings, worktrees
from minicoder.host.changes import position, session_changes
from minicoder.host.engine import engine_env

from .test_host import edit, home, repo, script, window  # noqa: F401 -- fixtures

KEYS = (*providers.KEY_NAMES, "MINICODER_BASE_URL", "OPENAI_BASE_URL", "MINICODER_MODEL", *settings.VARIABLES.values())


@pytest.fixture
def clean(monkeypatch):
    for name in KEYS:
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


def used(service=None):
    """What an engine would make of it."""
    with pytest.MonkeyPatch.context() as m:
        for name, value in engine_env(settings.environment(service)).items():
            m.setenv(name, value)
        config = Config.from_env()
    return config


# -- settings as variables -------------------------------------------------------------


def test_settings_reach_the_engine(clean, tmp_path):
    clean.chdir(tmp_path)
    settings.save({"mode": "auto", "web": True})
    assert (used().mode, used().web, used().memory) == ("auto", True, False)
    settings.save({"web": False})  # the others stay
    assert (used().mode, used().web) == ("auto", False)
    assert (used().max_context_tokens, used().browser_check) == (512_000, True)
    settings.save({"max_context": 128_000, "browser_check": False})
    assert (used().max_context_tokens, used().browser_check) == (128_000, False)


def test_a_variable_wins_and_the_page_hears_of_it(clean, tmp_path):
    clean.chdir(tmp_path)
    settings.save({"web": True, "mode": "auto"})
    clean.setenv("MINICODER_WEB", "0")
    assert (used().web, used().mode) == (False, "auto")
    shown = settings.describe()
    assert shown["values"]["web"] is False
    assert shown["fixed"] == {"web": "MINICODER_WEB"}
    clean.setenv("MINICODER_MAX_CONTEXT", "200000")
    clean.setenv("MINICODER_BROWSER_CHECK", "")  # only 0 turns it off
    assert settings.describe()["values"] | {"max_context": 200_000, "browser_check": True} == settings.describe()["values"]


@pytest.mark.parametrize("bad", [{"mode": "full"}, {"web": "yes"}, {"api_key": "x"}, {"unknown": 1}, "nope", {"max_context": 5}, {"max_context": True}])
def test_nonsense_is_not_saved(clean, bad):
    with pytest.raises(ValueError):
        settings.save(bad)
    assert not settings.FILE.exists()


@pytest.mark.parametrize("content", ["{ nope", "[]", '{"mode": "full", "web": 3, "x": 1, "memory": true}'])
def test_a_damaged_file_means_the_defaults(clean, content):
    settings.FILE.write_text(content)
    assert settings.read() == {**settings.DEFAULTS, "memory": "memory" in content}


# -- AGENTS.md -----------------------------------------------------------------------------


def test_rules_are_read_and_written(tmp_path):
    project = tmp_path / "cart"
    project.mkdir()
    assert settings.instructions(str(project))["project"] == {"path": str(project.resolve() / "AGENTS.md"), "text": ""}
    settings.save_instructions("", str(project))
    assert not (project / "AGENTS.md").exists()  # nothing to say is not a reason for a file
    settings.save_instructions("用中文回答\n", str(project))
    settings.save_instructions("for all\n")
    assert project_doc.USER_FILE.read_text() == "for all\n"
    assert settings.instructions(str(project))["project"]["text"] == "用中文回答\n"
    assert settings.instructions()["project"] is None


@pytest.mark.skipif(os.name == "nt", reason="needs symlinks")
def test_a_link_out_of_the_project_is_not_followed(tmp_path):
    project = tmp_path / "cart"
    project.mkdir()
    (tmp_path / "private").write_text("secret")
    (project / "AGENTS.md").symlink_to(tmp_path / "private")
    for use in (lambda: settings.instructions(str(project)), lambda: settings.save_instructions("x", str(project))):
        with pytest.raises(ValueError, match="somewhere else"):
            use()
    assert (tmp_path / "private").read_text() == "secret"
    (project / "AGENTS.md").unlink()
    (project / "CLAUDE.md").write_text("old")
    (project / "AGENTS.md").symlink_to("CLAUDE.md")
    settings.save_instructions("new", str(project))
    assert (project / "AGENTS.md").is_symlink() and (project / "CLAUDE.md").read_text() == "new"


# -- permission rules --------------------------------------------------------------------------


def test_rules_can_be_seen_and_taken_back():
    store = settings.RULES
    assert settings.rules()["rules"] == {"allow": [], "ask": [], "deny": []}
    store.parent.mkdir()
    store.write_text(json.dumps({"always": ["glob"], "allow": ["bash:git status", " web_fetch : a.com"], "deny": ["read_file:.env"]}))
    running = permissions.Permission(persist_path=store)
    assert running.check("web_fetch", {"url": "https://a.com"}) is None
    assert settings.rules()["rules"] == {"allow": ["bash:git status", "web_fetch:a.com", "glob"], "ask": [], "deny": ["read_file:.env"]}
    settings.remove_rule("allow", "web_fetch:a.com")
    settings.remove_rule("allow", "glob")
    settings.remove_rule("deny", "read_file:.env")
    assert settings.rules()["rules"] == {"allow": ["bash:git status"], "ask": [], "deny": []}
    assert running.check("web_fetch", {"url": "https://a.com"}) is not None  # at once
    assert "forbids" in running.check("read_file", {"file_path": ".env"})  # a conversation that runs keeps this one
    store.write_text('{"allow": ["nonsense"]}')
    assert "nonsense" in settings.rules()["problem"]
    with pytest.raises(ValueError, match="nonsense"):
        settings.remove_rule("allow", "nonsense")


def test_the_window_lets_the_page_ask_for_everything_it_needs():
    """desktop/src/host.rs has a list of its own, and what is missing there fails only in the window."""
    root = Path(__file__).parent.parent
    rust, types = (root / "desktop/src/host.rs").read_text(encoding="utf-8"), (root / "ui/src/protocol.ts").read_text(encoding="utf-8")

    def names(begin, end, pattern, text):
        return set(re.findall(pattern, text.split(begin)[1].split(end)[0], re.MULTILINE))

    asked = names("export interface Methods {", "\n}", r"^  (\w+):", types)
    assert asked - names("const METHODS", "];", r'"(\w+)"', rust) == {"save_provider", "remove_provider"}  # these have commands of their own
    assert names("export type Command", ");", r'type: "(\w+)"', types) <= names("const COMMANDS", "];", r'"(\w+)"', rust)


# -- through the pipe ------------------------------------------------------------------------


def test_new_settings_hold_in_open_conversations(window, script, home):  # noqa: F811
    script["before"] = ["ok"]
    script["after"] = ["ok"]
    session_id = window.open()
    window.send("user_message", session_id=session_id, text="before")
    window.wait(session_id, "session_saved")
    untouched = window.open()
    shown = window.ask("save_settings", values={"mode": "auto"})
    assert (shown["values"]["mode"], shown["busy"]) == ("auto", 0)
    for one in (session_id, untouched):
        window.until(lambda one=one: (window.find(one, "ready") or {}).get("mode") == "auto")
    assert window.find(session_id, "turn_started")["text"] == "before"
    window.send("user_message", session_id=session_id, text="after")
    window.wait(session_id, "turn_finished", 1)
    with pytest.raises(ValueError, match="mode"):
        window.ask("save_settings", values={"mode": "full"})


def test_a_running_turn_is_not_cut_off_by_new_settings(window, script):  # noqa: F811
    script["go"] = [edit("two"), "ok"]
    session_id = window.open()
    window.send("user_message", session_id=session_id, text="go")
    window.wait(session_id, "approval_requested")
    assert window.ask("save_settings", values={"memory": True})["busy"] == 1
    window.allow(session_id)
    assert window.wait(session_id, "turn_finished")["status"] == "done"


def test_only_the_window_adds_a_folder(window, repo, home):  # noqa: F811
    other = home / "other"
    other.mkdir()
    for method, name in (("open_session", "project"), ("instructions", "project")):
        with pytest.raises(ValueError, match="not one of the projects"):
            window.ask(method, **{name: str(other)})
    assert window.ask("add_project", path=str(other)) == {"path": str(other.resolve()), "contains_home": False}
    session_id = window.open(project=str(other.resolve()))
    assert window.find(session_id, "ready")["cwd"] == str(other.resolve())
    # started in the home directory, from an icon, is not a choice
    assert window.ask("add_project", path="~", chosen=False)["contains_home"]
    assert {p["name"] for p in window.ask("projects")} == {"other"}


def test_the_last_turn_by_itself(window, script, repo):  # noqa: F811
    script |= {"first": [edit("two")], "second": [[("write_file", {"file_path": "new.txt", "content": "x"})]]}
    for worktree in (False, True):
        session_id = window.open(worktree=worktree)
        assert window.ask("changes", session_id=session_id, last_turn=True) == []
        for nth, text in enumerate(("first", "second")):
            window.send("user_message", session_id=session_id, text=text)
            window.allow(session_id, nth)
            window.wait(session_id, "turn_finished", nth)

        def names(session_id=session_id, **which):
            return [Path(c["path"]).name for c in window.ask("changes", session_id=session_id, **which)]

        assert names() == ["a.txt", "new.txt"]
        assert names(last_turn=True) == ["new.txt"]
    assert window.ask("branch", session_id=session_id).startswith("minicoder/")


def test_a_snapshot_leaves_the_index_alone(repo, home):  # noqa: F811
    record = worktrees.create(str(repo), "s_1")
    copy = Path(record["path"])
    (copy / "a.txt").write_text("staged\n")
    worktrees._git(str(copy), "add", "a.txt")
    (copy / "a.txt").write_text("edited\n")
    (copy / "untracked.txt").write_text("u\n")
    before = worktrees._git(str(copy), "status", "--porcelain")
    now = position("s_1")
    assert now[1] and worktrees._git(str(copy), "status", "--porcelain") == before
    assert session_changes("s_1", now) == []
    (copy / "untracked.txt").write_text("v\n")
    (copy / "a.txt").unlink()
    found = {Path(c["path"]).name: c for c in session_changes("s_1", now)}
    assert (found["a.txt"]["status"], found["untracked.txt"]["status"]) == ("deleted", "modified")
    assert "-u\n+v" in found["untracked.txt"]["diff"]


# -- from an icon ------------------------------------------------------------------------------


@pytest.mark.skipif(os.name == "nt", reason="PATH is the same everywhere there")
def test_path_comes_from_the_login_shell(tmp_path, monkeypatch):
    shell = tmp_path / "shell"
    monkeypatch.setenv("SHELL", str(shell))

    def becomes(body):
        shell.write_text(f"#!/bin/sh\n{body}\n")
        shell.chmod(shell.stat().st_mode | stat.S_IXUSR)
        return pipe.login_path()

    assert becomes('echo "PATH=/greeting"; PATH=/mine:/bin; export PATH; eval "$2"; echo bye') == "/mine:/bin"
    assert becomes("exit 1") is None
    began = time.monotonic()
    monkeypatch.setattr(pipe.subprocess, "run", lambda *a, timeout, _run=pipe.subprocess.run, **k: _run(*a, timeout=0.2, **k))
    assert becomes("sleep 5") is None and time.monotonic() - began < 3
    monkeypatch.setenv("SHELL", str(tmp_path / "missing"))
    assert pipe.login_path() is None


def test_browser_offers_fetch_unless_explicitly_disabled(clean, tmp_path):
    clean.chdir(tmp_path)
    settings.save({"browser": True})
    assert used().web and settings.describe()["values"]["web"]
    settings.save({"web": False})
    settings.save({"mode": "auto"})
    assert not used().web and used().browser
    clean.setenv("MINICODER_WEB", "1")
    assert used().web
