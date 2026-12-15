"""Permission rules: what each pattern covers, and what wins over what."""

import json
import os
import sys
import threading
from pathlib import Path

import pytest

from minicoder import cli
from minicoder.permissions import Permission, Rule
from minicoder.repomap import RepoIndex
from minicoder.tools.glob_tool import GlobTool
from minicoder.tools.grep import GrepTool

needs_symlinks = pytest.mark.skipif(os.name == "nt", reason="creating symlinks needs a privilege on Windows")


@pytest.fixture
def work(tmp_path, monkeypatch):
    """A working directory with a home directory next to it."""
    home, work = tmp_path / "home", tmp_path / "work"
    (home / ".ssh").mkdir(parents=True)
    (home / ".ssh" / "id_rsa").write_text("KEY")
    (work / "src").mkdir(parents=True)
    (work / "src" / "a.py").write_text("token = 1\n")
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(home))
    monkeypatch.chdir(work)
    return work


def rules(tmp_path, ask=None, allow_all=False, **kinds):
    store = tmp_path / "rules.json"
    store.write_text(json.dumps(kinds), encoding="utf-8")
    permission = Permission(ask=ask, allow_all=allow_all, persist_path=store, workspace=Path.cwd())
    assert permission.problem is None
    return permission


def allowed(permission, tool, **arguments):
    return permission.check(tool, arguments) is None


# -- files -----------------------------------------------------------------------------


def test_reading_outside_the_working_directory_needs_a_yes(work, tmp_path):
    p = rules(tmp_path)
    assert allowed(p, "read_file", file_path="src/a.py")
    assert allowed(p, "read_file", file_path=str(work / "src" / "a.py"))
    assert allowed(p, "grep", pattern="x")
    for path in ("~/.ssh/id_rsa", "../home/.ssh/id_rsa", str(tmp_path), "src/../../home"):
        assert "outside the working directory" in p.check("read_file", {"file_path": path})
        assert not allowed(p, "grep", pattern="x", path=path)
        assert not allowed(p, "glob", pattern="*", path=path)
        assert not allowed(p, "read_document", file_path=path)


def test_without_a_workspace_nothing_is_outside(work):
    assert Permission().check("read_file", {"file_path": "/etc/hosts"}) is None


def test_directories_the_agent_points_to_can_be_read_but_not_written(work, tmp_path):
    logs = tmp_path / "logs"
    logs.mkdir()
    p = Permission(workspace=work, readable=lambda: [logs], ask=lambda *a: "deny")
    assert allowed(p, "read_file", file_path=str(logs / "bg_1.log"))
    assert p.outside("write_file", {"file_path": str(logs / "bg_1.log")})


@needs_symlinks
def test_a_link_counts_as_the_place_it_leads_to(work, tmp_path):
    (work / "notes.txt").symlink_to(Path.home() / ".ssh" / "id_rsa")
    (work / "keys").symlink_to(Path.home() / ".ssh")
    p = rules(tmp_path)
    assert not allowed(p, "read_file", file_path="notes.txt")
    assert not allowed(p, "read_file", file_path="keys/id_rsa")
    p = rules(tmp_path, deny=["read_file:~/.ssh/**"], allow_all=True)
    assert not allowed(p, "read_file", file_path="keys/id_rsa")
    # and a rule may itself be spelled through the link
    p = rules(tmp_path, deny=["read_file:keys/**"], allow_all=True)
    assert not allowed(p, "read_file", file_path="~/.ssh/id_rsa")


@pytest.mark.parametrize("path", [
    "~/.ssh/id_rsa", "~/.ssh", "~/.SSH/ID_RSA", "~/x/../.ssh/id_rsa", "../home/.ssh/id_rsa",
])
def test_deny_covers_every_spelling_and_every_file_tool(work, tmp_path, path):
    p = rules(tmp_path, deny=["read_file:~/.ssh/**"], allow_all=True)
    for tool in ("read_file", "read_document", "edit_file", "write_file"):
        refusal = p.check(tool, {"file_path": path})
        assert "read_file:~/.ssh/**" in refusal  # --yes does not help
    assert not allowed(p, "grep", pattern="x", path=path)
    assert allowed(p, "read_file", file_path="~/.sshx")


@pytest.mark.parametrize(("pattern", "hits", "misses"), [
    ("**/secrets/**", ["secrets", "secrets/a", "x/y/secrets/b/c", "/etc/secrets/k"], ["secrets.txt", "my-secrets/a"]),
    (".env", [".env", "x/.env", "/srv/.env"], [".env.example", "x.env"]),
    ("*.pem", ["a.pem", "x/b.PEM"], ["a.pem.txt"]),
    ("./private", ["private", "private/a"], ["x/private"]),
    ("data/*/raw", ["data/1/raw", "data/1/raw/f"], ["data/raw", "data/1/2/raw"]),
    ("a[1].txt", ["a[1].txt"], ["a1.txt"]),
])
def test_deny_patterns(work, tmp_path, pattern, hits, misses):
    p = rules(tmp_path, deny=[f"read_file:{pattern}"], allow_all=True)
    assert [h for h in hits if allowed(p, "read_file", file_path=h)] == []
    assert [m for m in misses if not allowed(p, "read_file", file_path=m)] == []


def test_allow_is_narrow(work, tmp_path):
    p = rules(tmp_path, allow=["edit_file:src/**"])
    assert allowed(p, "edit_file", file_path="src/a.py")
    assert allowed(p, "edit_file", file_path="src/new/b.py")
    for path in ("setup.py", "src/../setup.py", "SRC2/a.py", "~/src/a.py"):
        assert not allowed(p, "edit_file", file_path=path)
    assert not allowed(p, "write_file", file_path="src/a.py")  # only the tool it names


def test_allow_reaches_outside_only_with_an_absolute_path(work, tmp_path):
    for pattern in ("", ":*", ":**", ":**/id_rsa", ":../home/**"):
        p = rules(tmp_path, allow=[f"read_file{pattern}", f"edit_file{pattern}"])
        assert not allowed(p, "read_file", file_path="~/.ssh/id_rsa")
        assert not allowed(p, "edit_file", file_path="~/.ssh/id_rsa")
    p = rules(tmp_path, allow=["read_file:~/.ssh/*", "edit_file"])
    assert allowed(p, "read_file", file_path="~/.ssh/id_rsa")
    assert allowed(p, "edit_file", file_path="src/a.py")


def test_the_agents_own_settings_are_never_covered_by_a_general_grant(tmp_path, monkeypatch):
    home = Path.home()
    p = Permission(workspace=home)
    p.rules["allow"].append(Rule("edit_file"))
    assert allowed(p, "edit_file", file_path="~/notes.txt")
    assert not allowed(p, "edit_file", file_path="~/.minicoder/permissions.json")
    assert not allowed(p, "edit_file", file_path="~/.minicoder/hooks.json")


# -- searches ------------------------------------------------------------------------------


@needs_symlinks
def test_searches_leave_out_protected_files_and_links_to_elsewhere(work, tmp_path):
    (work / "secrets").mkdir()
    (work / "secrets" / "k.txt").write_text("token = 2\n")
    (work / ".env").write_text("token = 3\n")
    (work / "link.txt").symlink_to(Path.home() / ".ssh" / "id_rsa")
    p = rules(tmp_path, deny=["read_file:**/secrets/**"], ask=None)
    grep = GrepTool(visible=p.visible)
    result = grep.execute("token|KEY")
    assert "a.py:1" in result and ".env:1" in result
    assert "k.txt" not in result and "link.txt" not in result
    assert "2 left out" in result
    found = GlobTool(visible=p.visible).execute("**/*.txt")
    assert "k.txt" not in found and "link.txt" not in found and "left out" in found
    assert "id_rsa" not in GlobTool(visible=p.visible).execute("../home/.ssh/*")

    index = RepoIndex(str(work), visible=p.visible)
    assert index.list_files() == [".env", "src/a.py"]

    # a file the user wants to be asked about is not read on the side either
    (tmp_path / "rules.json").write_text('{"ask": ["read_file:.env"]}')
    p = Permission(persist_path=tmp_path / "rules.json", workspace=work)
    assert ".env" not in GrepTool(visible=p.visible).execute("token")


def test_an_approved_search_elsewhere_works(work, tmp_path):
    p = rules(tmp_path)
    assert "id_rsa:1: KEY" in GrepTool(visible=p.visible).execute("KEY", "~")
    assert "left out" not in GrepTool(visible=p.visible).execute("KEY", "~")


# -- bash ----------------------------------------------------------------------------------


@pytest.mark.parametrize(("command", "expected"), [
    ("git status", True), ("git status -s", True), ("  git status ", True),
    ("git statusx", False), ("git push", False), ("git", False), ("GIT status", False),
    ("git status && rm x", False), ("git status; rm x", False), ("git status | sh", False),
    ("git status > ~/.bashrc", False), ("git status $(rm x)", False), ("git status `rm x`", False),
    ("git status\nrm x", False), ("git status $HOME", False), ("git status &", False), ("git status \\\n; rm x", False),
])
def test_bash_allow_is_a_prefix_of_one_simple_command(work, tmp_path, command, expected):
    assert allowed(rules(tmp_path, allow=["bash:git status"]), "bash", command=command) is expected


@pytest.mark.parametrize(("command", "stopped"), [
    ("git push", True), ("git  push origin", True), ("cd x && git push", True), ("true; git push -f", True),
    ("echo $(git push)", True), ("GIT_SSH=x git push", True), ("a | (git push)", True),
    ("git pushx", False), ("echo git push", False),
])
def test_bash_deny_looks_at_every_part(work, tmp_path, command, stopped):
    assert allowed(rules(tmp_path, deny=["bash:git push"], allow_all=True), "bash", command=command) is not stopped


def test_exact_bash_rule(work, tmp_path):
    p = rules(tmp_path, allow=["bash:=cat a.txt"])
    assert allowed(p, "bash", command="cat a.txt")
    assert not allowed(p, "bash", command="cat a.txt b.txt")


# -- hosts ---------------------------------------------------------------------------------


@pytest.mark.parametrize(("rule", "url", "expected"), [
    ("docs.python.org", "https://docs.python.org/3/", True),
    ("docs.python.org", "https://DOCS.python.org./3/", True),
    ("docs.python.org", "https://python.org/", False),
    ("docs.python.org", "https://x.docs.python.org/", False),
    ("docs.python.org", "https://docs.python.org.evil.com/", False),
    ("docs.python.org", "https://docs.python.org@evil.com/", False),
    ("docs.python.org", "https://evil.com\\@docs.python.org/", False),
    ("docs.python.org", "https://evil.com/docs.python.org", False),
    ("*.python.org", "https://docs.python.org/", True),
    ("*.python.org", "https://python.org/", True),
    ("*.python.org", "https://notpython.org/", False),
    ("*", "https://example.com/", True),
])
def test_allowed_hosts(work, tmp_path, rule, url, expected):
    assert allowed(rules(tmp_path, allow=[f"web_fetch:{rule}"]), "web_fetch", url=url) is expected


def test_denied_hosts_include_their_subdomains(work, tmp_path):
    p = rules(tmp_path, deny=["web_fetch:evil.com"], allow_all=True)
    assert not allowed(p, "web_fetch", url="http://a.b.evil.com/")
    assert allowed(p, "web_fetch", url="http://notevil.com/")


def test_search_runs_unless_a_rule_says_otherwise(work, tmp_path):
    assert allowed(rules(tmp_path), "web_search", query="x")
    assert not allowed(rules(tmp_path, ask=None, deny=["web_search"]), "web_search", query="x")


# -- precedence and remembering ------------------------------------------------------------


def test_precedence(work, tmp_path):
    asked = []
    p = rules(tmp_path, ask=lambda name, args: asked.append(name) or "deny",
              deny=["bash:rm"], allow=["bash", "edit_file"])
    p.rules["ask"].append(Rule.parse("edit_file:src/**"))
    assert not allowed(p, "bash", command="rm x") and asked == []  # deny before allow, without a question
    assert allowed(p, "bash", command="ls | wc") and asked == []
    assert not allowed(p, "edit_file", file_path="src/a.py") and asked == ["edit_file"]  # ask before allow
    assert allowed(p, "edit_file", file_path="b.py")


def test_always_adds_the_narrowest_useful_rule(work, tmp_path):
    p = rules(tmp_path)
    home = Path.home().resolve().as_posix()
    (Path.home() / "docs").mkdir()

    def rule(tool, **arguments):
        return p.always_rule(tool, arguments)

    assert rule("edit_file", file_path="a.py") == "edit_file"
    assert rule("edit_file", file_path="~/x.txt") == f"edit_file:{home}/x.txt"
    assert rule("read_file", file_path="~/.ssh/id_rsa") == f"read_file:{home}/.ssh/id_rsa"
    assert rule("grep", pattern="x", path="~/docs") == f"grep:{home}/docs/**"
    assert rule("grep", pattern="x", path="~") is None  # that would be everything
    assert rule("bash", command="pytest -q") == "bash:=pytest -q"
    assert rule("bash", command="cd x && pytest") is None
    assert rule("web_fetch", url="https://Docs.Python.org/3/") == "web_fetch:docs.python.org"
    assert rule("web_fetch", url="file:///etc/passwd") is None
    assert rule("mcp__fs__write", path="x") == "mcp__fs__write"
    p.rules["ask"].append(Rule("edit_file"))
    assert rule("edit_file", file_path="a.py") is None


def test_a_grant_is_kept_next_to_rules_written_meanwhile(work, tmp_path):
    p = rules(tmp_path, ask=lambda *a: "always", deny=["bash:rm"])
    store = tmp_path / "rules.json"
    store.write_text(json.dumps({"deny": ["bash:rm", "bash:dd"], "always": ["write_file"]}))
    assert allowed(p, "web_fetch", url="https://example.com/a")
    assert json.loads(store.read_text()) == {
        "deny": ["bash:rm", "bash:dd"], "always": ["write_file"], "allow": ["web_fetch:example.com"],
    }
    assert [f.name for f in tmp_path.iterdir() if f.suffix == ".tmp"] == []
    again = Permission(persist_path=store, workspace=work)
    assert allowed(again, "web_fetch", url="https://example.com/b")
    assert allowed(again, "write_file", file_path="x")  # granted by an older version
    assert not allowed(again, "bash", command="dd if=x")


def test_always_without_a_rule_counts_once(work, tmp_path):
    asked = []
    p = rules(tmp_path, ask=lambda *a: asked.append(1) or "always")
    for _ in range(2):
        assert allowed(p, "bash", command="cd x && pytest")
    assert len(asked) == 2 and json.loads((tmp_path / "rules.json").read_text()) == {}


@pytest.mark.parametrize("content", [
    "{ nope", "[]", '{"deny": "read_file"}', '{"deny": ["read_flie:~/.ssh/**"]}', '{"deny": ["read_file:"]}',
    '{"denied": []}', '{"deny": [1]}', '{"deny": ["web_search:x"]}',
])
def test_rules_that_cannot_be_understood_are_reported_and_kept(work, tmp_path, content, monkeypatch, capsys):
    store = tmp_path / "rules.json"
    store.write_text(content)
    p = Permission(ask=lambda *a: "always", persist_path=store, workspace=work)
    assert "rules.json" in p.problem
    assert allowed(p, "bash", command="ls")
    assert store.read_text() == content  # not overwritten by the grant

    # and the program does not start: every deny rule would be gone in silence
    monkeypatch.setattr(cli, "DEFAULT_STORE", store)
    monkeypatch.setenv("OPENAI_API_KEY", "test")
    monkeypatch.setattr(sys, "argv", ["minicoder", "-p", "hi", "--yes"])
    with pytest.raises(SystemExit) as stop:
        cli.main()
    assert stop.value.code == 1
    assert "Cannot use the permission rules" in capsys.readouterr().err


def test_unusable_arguments_do_not_crash_the_check(work, tmp_path):
    p = rules(tmp_path, deny=["read_file:**/x", "bash:rm", "web_fetch:x.com"], ask=lambda *a: "deny")
    for tool in ("read_file", "grep", "bash", "web_fetch", "edit_file"):
        for value in (None, 1, ["a"], "", "a\0b", "~nobody-here/x"):
            p.check(tool, {"file_path": value, "path": value, "command": value, "url": value})
            p.always_rule(tool, {"file_path": value, "path": value, "command": value, "url": value})


def test_prompt_shows_the_rule_and_no_control_characters(monkeypatch, capsys):
    monkeypatch.setattr(cli, "pt_prompt", lambda *a, **k: "a")
    url = "https://example.com/" + "x" * 100
    assert cli._ask_permission("web_fetch", {"url": url}, always="web_fetch:example.com") == "always"
    shown = capsys.readouterr().out
    assert url in shown and "web_fetch:example.com" in shown
    cli._ask_permission("read_file", {"file_path": "/x\x1b[2K/y"}, outside=True)
    shown = capsys.readouterr().out
    assert "outside the working directory" in shown and "\x1b[2K" not in shown


def test_checks_from_several_threads(work, tmp_path):
    p = rules(tmp_path, ask=lambda *a: "always")
    threads = [threading.Thread(target=p.check, args=("web_fetch", {"url": f"https://h{i}.com"})) for i in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(json.loads((tmp_path / "rules.json").read_text())["allow"]) == 20
