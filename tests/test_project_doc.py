"""AGENTS.md in the system prompt (改造 I)."""

import os

import pytest

from minicoder import Agent, project_doc
from minicoder.demo import ScriptedLLM
from minicoder.project_doc import find_project_docs, load_project_doc
from minicoder.tools.agent import AgentTool


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    (root / ".git").mkdir(parents=True)
    (root / ".git" / "HEAD").write_text("ref: refs/heads/main")
    (root / "pkg" / "deep").mkdir(parents=True)
    (tmp_path / "AGENTS.md").write_text("outside")
    (root / "AGENTS.md").write_text("root rule")
    (root / "pkg" / "deep" / "AGENTS.md").write_text("deep rule")
    return root


def test_files_run_from_git_root_to_cwd(repo):
    docs = find_project_docs(str(repo / "pkg" / "deep"))
    assert docs == [repo / "AGENTS.md", repo / "pkg" / "deep" / "AGENTS.md"]
    text = load_project_doc(docs)
    assert text.index("root rule") < text.index("deep rule")
    assert "outside" not in text


def test_worktree_git_file_marks_the_root(repo):
    (repo / "pkg" / ".git").write_text("gitdir: elsewhere")
    assert find_project_docs(str(repo / "pkg" / "deep")) == [repo / "pkg" / "deep" / "AGENTS.md"]


def test_an_empty_git_directory_is_not_a_repository(repo):
    (repo / "pkg" / "deep" / ".git").mkdir()  # what the sandbox puts where there is none
    assert find_project_docs(str(repo / "pkg" / "deep"))[0] == repo / "AGENTS.md"


def test_the_users_own_file_comes_first(repo):
    project_doc.USER_FILE.parent.mkdir()
    project_doc.USER_FILE.write_text("answer in Chinese")
    docs = find_project_docs(str(repo))
    assert docs == [project_doc.USER_FILE, repo / "AGENTS.md"]
    assert load_project_doc(docs).index("answer in Chinese") < load_project_doc(docs).index("root rule")


def test_without_git_only_cwd_counts(tmp_path):
    (tmp_path / "AGENTS.md").write_text("parent")
    sub = tmp_path / "sub"
    sub.mkdir()
    assert find_project_docs(str(sub)) == []
    assert load_project_doc([]) is None


def test_links_must_stay_inside_the_repository(repo, tmp_path):
    (tmp_path / "secret").write_text("key")
    (repo / "CLAUDE.md").write_text("shared")
    os.symlink(tmp_path / "secret", repo / "pkg" / "AGENTS.md")
    (repo / "AGENTS.md").unlink()
    os.symlink("CLAUDE.md", repo / "AGENTS.md")
    assert find_project_docs(str(repo / "pkg")) == [repo / "AGENTS.md"]


def test_the_closest_file_gets_its_space_first(repo):
    (repo / "AGENTS.md").write_text("规则" * 100, encoding="utf-8")  # 600 bytes
    text = load_project_doc(find_project_docs(str(repo / "pkg" / "deep")), max_bytes=100)
    assert "deep rule" in text
    assert "[... cut at 91 of 600 bytes]" in text
    assert "�" not in text  # cut between characters, not inside one


def test_prompt_contains_it_for_sub_agents_too():
    agent = Agent(llm=ScriptedLLM([]), tools=[AgentTool()], project_doc="use {tabs}")
    assert "# Project instructions" in agent._system
    assert "use {tabs}" in agent._system
    assert "use {tabs}" in agent.tools[0]._new_subagent()._system
    assert "# Project instructions" not in Agent(llm=ScriptedLLM([]), tools=[])._system
