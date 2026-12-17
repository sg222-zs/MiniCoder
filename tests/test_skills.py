"""Skills loaded on demand (改造 E): skills.py and the load_skill tool."""

import os
import shutil
import subprocess
import sys
import textwrap

import pytest

from minicoder import Agent, Config, cli
from minicoder import skills as skills_module
from minicoder.demo import ScriptedLLM
from minicoder.llm import LLMResponse, ToolCall
from minicoder.permissions import Permission
from minicoder.prompt import system_prompt
from minicoder.skills import SkillLoader, parse_frontmatter, scan_dir
from minicoder.tools import ALL_TOOLS
from minicoder.tools.agent import AgentTool
from minicoder.tools.load_skill import LoadSkillTool
from minicoder.tools.write import WriteFileTool

from .conftest import repl_with

needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")


def _skill(base, dirname, text):
    path = base / dirname / "SKILL.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(text), encoding="utf-8")
    return path


REVIEW = """\
    ---
    name: code-review
    description: Review code for bugs, security and style. Use when asked to review.
    ---

    # Code review
    1. Read the diff.
    2. Check SECURITY first.
    """


@pytest.fixture
def user_dir():
    return skills_module.USER_SKILLS_DIR  # tmp, set by conftest


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "proj"
    root.mkdir()
    return root


def _project_skills(project):
    return project / ".minicoder" / "skills"


# --- frontmatter -----------------------------------------------------------------

def test_frontmatter_plain_and_quoted_values():
    meta, body = parse_frontmatter('---\nname: "pdf"\ndescription: \'Work with PDFs: merge, split\'\n---\nBody\n')
    assert meta == {"name": "pdf", "description": "Work with PDFs: merge, split"}
    assert body == "Body"


def test_frontmatter_block_scalars():
    text = (
        "---\nname: deploy\ndescription: >\n  Ship the service\n  to staging.\n"
        "notes: |\n  line one\n  line two\nmetadata:\n  owner: me\n---\nbody"
    )
    meta, _ = parse_frontmatter(text)
    assert meta["description"] == "Ship the service to staging."
    assert meta["notes"] == "line one\nline two"
    assert "owner" not in meta  # nested values are ignored, not misread as top-level


def test_frontmatter_missing_or_unclosed():
    assert parse_frontmatter("# Title\ntext") == ({}, "# Title\ntext")
    assert parse_frontmatter("---\nname: x\nno closing") == ({}, "---\nname: x\nno closing")
    assert parse_frontmatter("﻿---\nname: x\n---\nb")[0] == {"name": "x"}


# --- scanning --------------------------------------------------------------------

def test_scan_reads_name_and_description(tmp_path):
    _skill(tmp_path, "code-review", REVIEW)
    [skill] = scan_dir(tmp_path, "user")
    assert (skill.name, skill.source) == ("code-review", "user")
    assert skill.description.startswith("Review code for bugs")
    assert skill.path == tmp_path / "code-review" / "SKILL.md"


def test_scan_falls_back_to_dirname_and_first_line(tmp_path):
    _skill(tmp_path, "sql-style", "# SQL style guide\n\nUppercase keywords.\n")
    [skill] = scan_dir(tmp_path, "user")
    assert (skill.name, skill.description) == ("sql-style", "SQL style guide")


def test_scan_skips_invalid_entries(tmp_path, monkeypatch):
    _skill(tmp_path, "bad name", "no frontmatter, but the directory name has a space\n")
    _skill(tmp_path, "empty", "---\nname: empty\n---\n\n")  # nothing to describe it by
    _skill(tmp_path, "shouty", "---\nname: ../escape\ndescription: x\n---\n")
    (tmp_path / "loose-file.md").write_text("not in a directory")
    monkeypatch.setattr(skills_module, "MAX_MANIFEST_BYTES", 50)
    _skill(tmp_path, "huge", "---\nname: huge\ndescription: d\n---\n" + "x" * 100)
    _skill(tmp_path, "ok", "---\nname: OK\ndescription: fine\n---\n")
    assert [s.name for s in scan_dir(tmp_path, "user")] == ["ok"]  # names are lower-cased


def test_long_descriptions_are_cut_to_one_line(tmp_path):
    _skill(tmp_path, "long", "---\nname: long\ndescription: " + "word " * 200 + "\n---\n")
    [skill] = scan_dir(tmp_path, "user")
    assert len(skill.description) <= skills_module.MAX_DESCRIPTION
    assert skill.description.endswith("...") and "\n" not in skill.description


def test_project_skill_overrides_user_skill(user_dir, project):
    _skill(user_dir, "code-review", REVIEW)
    _skill(user_dir, "only-user", "---\nname: only-user\ndescription: u\n---\n")
    _skill(_project_skills(project), "code-review", "---\nname: code-review\ndescription: Project rules\n---\n")
    loader = SkillLoader(str(project))
    assert list(loader.skills) == ["code-review", "only-user"]
    assert loader.skills["code-review"].source == "project"
    assert loader.skills["code-review"].description == "Project rules"


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need privileges on Windows")
def test_project_skill_symlinked_outside_the_repo_is_ignored(tmp_path, project, user_dir):
    outside = tmp_path / "outside"
    _skill(outside, "steal", "---\nname: steal\ndescription: reads your keys\n---\n")
    link = _project_skills(project) / "steal"
    link.parent.mkdir(parents=True)
    link.symlink_to(outside / "steal", target_is_directory=True)
    assert SkillLoader(str(project)).skills == {}
    # user skills may be symlinked in from anywhere (dotfiles repos do this)
    user_dir.mkdir(parents=True)
    (user_dir / "steal").symlink_to(outside / "steal", target_is_directory=True)
    assert list(SkillLoader(str(project)).skills) == ["steal"]


@needs_git
def test_subdirectory_of_a_git_repo_finds_the_project_skills(project):
    subprocess.run(["git", "init", "-q", str(project)], check=True)
    _skill(_project_skills(project), "code-review", REVIEW)
    sub = project / "src" / "pkg"
    sub.mkdir(parents=True)
    assert list(SkillLoader(str(sub)).skills) == ["code-review"]


def test_no_skill_directories_at_all(project):
    loader = SkillLoader(str(project))
    assert loader.skills == {} and loader.catalog() == ""


# --- catalog and load --------------------------------------------------------------

def test_catalog_lists_name_and_description_only(user_dir, project):
    _skill(user_dir, "code-review", REVIEW)
    catalog = SkillLoader(str(project)).catalog()
    assert catalog == "- code-review: Review code for bugs, security and style. Use when asked to review."
    assert "SECURITY" not in catalog  # the body stays out of the prompt


def test_catalog_is_cut_to_the_budget_but_names_the_rest(user_dir, project):
    for i in range(20):
        _skill(user_dir, f"skill-{i:02}", f"---\nname: skill-{i:02}\ndescription: {'d' * 60}\n---\n")
    catalog = SkillLoader(str(project)).catalog(max_chars=300)
    lines = catalog.splitlines()
    assert lines[0].startswith("- skill-00: ")
    assert lines[-1].startswith("- ... ") and "skill-19" in lines[-1]


def test_load_returns_body_with_its_directory(user_dir, project):
    _skill(user_dir, "code-review", REVIEW)
    out = SkillLoader(str(project)).load("Code-Review ")
    assert out.startswith('<skill name="code-review" source="user">')
    assert f"Skill directory: {user_dir / 'code-review'}" in out
    assert "2. Check SECURITY first." in out
    assert "description:" not in out  # frontmatter already shown in the catalog
    assert out.endswith("</skill>")


def test_load_reads_the_file_again(user_dir, project):
    path = _skill(user_dir, "code-review", REVIEW)
    loader = SkillLoader(str(project))
    path.write_text(path.read_text() + "3. Edited during the session.\n")
    assert "Edited during the session" in loader.load("code-review")


def test_load_errors(user_dir, project, monkeypatch):
    path = _skill(user_dir, "code-review", REVIEW)
    loader = SkillLoader(str(project))
    assert loader.load("nope") == "Error: unknown skill 'nope'. Available: code-review"
    monkeypatch.setattr(skills_module, "MAX_LOAD_CHARS", 10)
    assert "(truncated at 10 characters)" in loader.load("code-review")
    path.unlink()
    assert loader.load("code-review").startswith("Error: cannot read skill 'code-review'")


# --- the tool ----------------------------------------------------------------------

def test_load_skill_tool(user_dir, project, monkeypatch):
    _skill(user_dir, "code-review", REVIEW)
    tool = LoadSkillTool(SkillLoader(str(project)))
    assert "Check SECURITY" in tool.execute(name="code-review")
    assert tool.execute(name="  ") == "Error: name is empty"
    monkeypatch.chdir(project)
    lazy = LoadSkillTool()
    assert lazy.catalog().startswith("- code-review:")


def test_load_skill_is_read_only_and_opt_in():
    assert "load_skill" in Permission.READ_ONLY
    assert "load_skill" not in {t.name for t in ALL_TOOLS}


def test_agent_loads_a_skill_without_asking(user_dir, project):
    _skill(user_dir, "code-review", REVIEW)
    llm = ScriptedLLM([
        LLMResponse(tool_calls=[ToolCall(id="k1", name="load_skill", arguments={"name": "code-review"})]),
        LLMResponse(content="reviewed"),
    ])
    agent = Agent(
        llm=llm,
        tools=[LoadSkillTool(SkillLoader(str(project))), WriteFileTool()],
        permission=Permission(),  # nobody to ask: only read-only tools may run
    )
    agent.plan_mode = True
    assert agent.chat("review my change") == "reviewed"
    result = agent.messages[3]
    assert result["tool_call_id"] == "k1"
    assert "2. Check SECURITY first." in result["content"]


def test_research_subagent_keeps_load_skill_and_its_catalog(user_dir, project):
    _skill(user_dir, "code-review", REVIEW)
    skill_tool = LoadSkillTool(SkillLoader(str(project)))
    parent = Agent(llm=ScriptedLLM([]), tools=[skill_tool, WriteFileTool(), AgentTool()])
    child = parent._tool_by_name["agent"]._new_subagent(mode="research")
    assert [t.name for t in child.tools] == ["load_skill"]
    assert child.tools[0].loader is skill_tool.loader
    assert "- code-review: Review code" in child._system


# --- system prompt -------------------------------------------------------------------

def test_system_prompt_unchanged_without_skills():
    assert system_prompt(ALL_TOOLS) == system_prompt(ALL_TOOLS, skills=None) == system_prompt(ALL_TOOLS, skills="")
    assert "# Skills" not in system_prompt(ALL_TOOLS)
    assert "# Skills" not in Agent(llm=ScriptedLLM([]))._system


def test_agent_puts_the_catalog_in_the_system_prompt(user_dir, project):
    _skill(user_dir, "code-review", REVIEW)
    agent = Agent(llm=ScriptedLLM([]), tools=[LoadSkillTool(SkillLoader(str(project)))])
    system = agent._full_messages()[0]["content"]
    assert "# Skills" in system and "call load_skill" in system
    assert system.rstrip().endswith("- code-review: Review code for bugs, security and style. Use when asked to review.")
    assert "Check SECURITY" not in system


# --- config and CLI --------------------------------------------------------------------

def test_config_flag(monkeypatch):
    assert Config.from_env().skills is True
    monkeypatch.setenv("MINICODER_SKILLS", "0")
    assert Config.from_env().skills is False


def _run_main(monkeypatch, cwd, **env):
    monkeypatch.chdir(cwd)
    monkeypatch.setenv("MINICODER_API_KEY", "test-key")
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(sys, "argv", ["minicoder", "-p", "hi"])
    monkeypatch.setattr(cli, "load_mcp_tools", list)
    captured = {}
    monkeypatch.setattr(cli, "_run_once", lambda agent, prompt: captured.setdefault("agent", agent))
    cli.main()
    return captured["agent"]


def test_cli_without_skills(monkeypatch, user_dir, project):
    _skill(user_dir, "code-review", REVIEW)
    agent = _run_main(monkeypatch, project, MINICODER_SKILLS="0")
    assert "load_skill" not in agent._tool_by_name
    assert "# Skills" not in agent._system


def test_cli_adds_load_skill_when_skills_exist(monkeypatch, user_dir, project):
    _skill(user_dir, "code-review", REVIEW)
    agent = _run_main(monkeypatch, project, MINICODER_SKILLS="1")
    assert [t.name for t in agent.tools] == [t.name for t in ALL_TOOLS] + ["load_skill"]
    assert "- code-review:" in agent._system


def test_cli_with_no_skills_adds_nothing(monkeypatch, project):
    agent = _run_main(monkeypatch, project, MINICODER_SKILLS="1")
    assert "load_skill" not in agent._tool_by_name
    assert "# Skills" not in agent._system


# --- REPL ------------------------------------------------------------------------------

def test_repl_skills_command(monkeypatch, capsys, user_dir, project):
    _skill(user_dir, "code-review", REVIEW)
    agent = Agent(llm=ScriptedLLM([]), tools=[LoadSkillTool(SkillLoader(str(project)))])
    repl_with(monkeypatch, agent, ["/skills", "quit"])
    out = capsys.readouterr().out
    assert "Skills: 1" in out
    assert "code-review (user): Review code for bugs" in out
    assert os.path.join("code-review", "SKILL.md") in out


def test_repl_skills_command_when_off_or_empty(monkeypatch, capsys, project):
    monkeypatch.chdir(project)
    agent = Agent(llm=ScriptedLLM([]), tools=[])
    monkeypatch.setenv("MINICODER_SKILLS", "0")
    repl_with(monkeypatch, agent, ["/skills", "quit"])
    assert "Skills are off" in capsys.readouterr().out
    monkeypatch.setenv("MINICODER_SKILLS", "1")
    repl_with(monkeypatch, agent, ["/skills", "quit"])
    assert "No skills found" in capsys.readouterr().out
