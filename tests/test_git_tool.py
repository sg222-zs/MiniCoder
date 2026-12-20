"""The git tool: commits that the sandbox cannot make, with nothing run that the sandbox could have written."""
import subprocess

import pytest

from minicoder.permissions import Permission
from minicoder.tools.git import GitTool, destructive


def git(root, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.org", *args], cwd=root,
                          check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "global.gitconfig"))
    (tmp_path / "global.gitconfig").write_text("[user]\n\tname = t\n\temail = t@example.org\n")
    root = tmp_path / "work"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    (root / "a.txt").write_text("one\n")
    git(root, "add", ".")
    git(root, "commit", "-qm", "start")
    return root


def test_commit_and_branch_without_hooks(repo):
    hook = repo / ".git/hooks/pre-commit"
    hook.write_text(f"#!/bin/sh\ntouch {repo}/hook-ran\n")
    hook.chmod(0o755)
    tool = GitTool(str(repo))
    (repo / "a.txt").write_text("two\n")
    assert "Error" not in tool.execute(["add", "a.txt"])
    out = tool.execute(["commit", "-m", "-Fix: the value"])  # a message that looks like an option is still a message
    assert "Error" not in out, out
    assert git(repo, "log", "-1", "--format=%s") == "-Fix: the value"
    assert not (repo / "hook-ran").exists()
    assert "Error" not in tool.execute(["branch", "rescue", "HEAD~1"])
    assert git(repo, "rev-parse", "rescue") == git(repo, "rev-parse", "HEAD~1")
    assert "Error" not in tool.execute(["log", "--oneline"])


@pytest.mark.parametrize("args, reason", [
    (["push"], "not offered"),
    (["config", "core.hooksPath", "x"], "not offered"),
    (["commit", "-c", "HEAD"], "-c"),
    (["-c", "core.pager=x", "status"], "not offered"),
    (["rebase", "-x", "make", "HEAD~1"], "-x"),
    (["rebase", "--exec=make", "HEAD~1"], "--exec"),
    (["rebase", "-i", "HEAD~1"], "-i"),
    (["commit", "-F", "/etc/passwd"], "-F"),
    (["commit", "-F/etc/passwd"], "-F"),
    (["commit", "--file=/etc/passwd"], "--file"),
    (["commit"], "-m"),
    (["add", "--pathspec-from-file=/etc/passwd"], "--pathspec-from-file"),
    (["tag", "-s", "v1", "-m", "x"], "-s"),
    (["checkout", "--recurse-submodules", "main"], "--recurse-submodules"),
])
def test_refused(repo, args, reason):
    assert reason in GitTool(str(repo)).execute(args)


def test_configuration_the_sandbox_could_write_is_refused(repo):
    tool = GitTool(str(repo))
    (repo / "clean.sh").write_text("#!/bin/sh\ncat\n")
    git(repo, "config", "filter.x.clean", "./clean.sh")
    assert "clean.sh" in tool.execute(["add", "a.txt"])
    git(repo, "config", "filter.x.clean", "cat")  # a program of the system is the user's own
    assert "Error" not in tool.execute(["add", "a.txt"])
    git(repo, "config", "--unset", "filter.x.clean")
    (repo / "extra.gitconfig").write_text("[core]\n\tautocrlf = false\n")
    git(repo, "config", "include.path", "../extra.gitconfig")
    assert "extra.gitconfig" in tool.execute(["status"])


def test_only_the_repository_of_the_working_directory(repo):
    sub = repo / "sub"
    sub.mkdir()
    assert "repository root" in GitTool(str(sub)).execute(["status"])
    nested = repo / "nested"
    nested.mkdir()
    git(nested, "init", "-q")
    assert "Error" not in GitTool(str(repo)).execute(["status"])


def test_what_can_lose_work():
    assert destructive(["reset", "--hard", "HEAD~1"]) and destructive(["checkout", "--", "a.txt"])
    assert destructive(["restore", "a.txt"]) and not destructive(["restore", "--staged", "a.txt"])
    assert destructive(["branch", "-D", "x"]) and destructive(["stash", "drop"]) and destructive(["rebase", "main"])
    assert not destructive(["commit", "-m", "x"]) and not destructive(["branch", "x"]) and not destructive(["reset", "HEAD"])


def test_permissions(repo):
    unattended = Permission(workspace=repo, mode="auto")
    unattended.unattended = True
    assert unattended.check("git", {"args": ["commit", "-m", "x"]}) is None
    assert unattended.check("git", {"args": ["status"]}) is None
    assert "Permission denied" in unattended.check("git", {"args": ["reset", "--hard", "HEAD~1"]})
    asked = []
    review = Permission(workspace=repo, mode="review", ask=lambda *call: asked.append(call) or "deny")
    assert review.check("git", {"args": ["log"]}) is None and not asked
    assert review.check("git", {"args": ["commit", "-m", "x"]}) is not None and len(asked) == 1


def test_without_a_configured_name(repo, tmp_path, monkeypatch):
    (tmp_path / "global.gitconfig").write_text("")
    monkeypatch.setenv("HOME", str(tmp_path))
    (repo / "a.txt").write_text("three\n")
    tool = GitTool(str(repo))
    assert "Error" not in tool.execute(["commit", "-am", "update"])
    assert git(repo, "log", "-1", "--format=%an") == "MiniCoder"
