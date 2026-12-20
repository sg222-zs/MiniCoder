"""The skills that we bring along, and those that come with a project."""

from pathlib import Path

import pytest

import minicoder
from minicoder import Agent, trust
from minicoder import skills as skills_module
from minicoder.context import _approx_tokens
from minicoder.demo import ScriptedLLM
from minicoder.llm import LLMResponse
from minicoder.notes import is_note
from minicoder.permissions import Permission
from minicoder.skills import SkillLoader, parse_frontmatter, scan_dir
from minicoder.tools.load_skill import LoadSkillTool

BUILTIN = Path(minicoder.__file__).parent / "builtin"
EXAMPLES = Path(__file__).parent.parent / "examples" / "skills"


@pytest.fixture
def builtin(monkeypatch):
    monkeypatch.setattr(skills_module, "BUILTIN_DIR", BUILTIN)


def add(root, name, text="Do it.", header=""):
    folder = root / name
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "SKILL.md").write_text(f"---\nname: {name}\ndescription: Does {name}.\n{header}---\n{text}\n", encoding="utf-8")


def test_ours_are_short_and_say_when_to_use_them(builtin, tmp_path):
    loader = SkillLoader(str(tmp_path))
    assert set(loader.skills) == {"commit", "init", "skill-creator", "research", "office", "data-analysis"}
    for skill in [*loader.skills.values(), *scan_dir(EXAMPLES, "user")]:
        meta, body = parse_frontmatter(skill.path.read_text(encoding="utf-8"))
        assert len(body.splitlines()) <= 60 and _approx_tokens(body) <= 800, skill.name
        assert "allowed-tools" not in meta
        assert len(meta["description"]) <= skills_module.MAX_DESCRIPTION
    # commit and init only the user can start, so the model is not told about them; the others are for any task (U6e)
    assert [line.split(":")[0] for line in loader.catalog().splitlines()] == ["- data-analysis", "- office", "- research", "- skill-creator"]
    assert loader.load("commit").startswith("Error: only the user") and "git status" in loader.load("commit", by_user=True)


def test_the_more_specific_one_wins(builtin, tmp_path):
    loader = SkillLoader(str(tmp_path))
    add(loader.user_dir, "debug", "mine")
    add(loader.user_dir, "commit", "mine")
    add(loader.project_dir, "debug", "theirs")
    loader.scan()
    assert (loader.skills["debug"].source, loader.skills["commit"].source, loader.skills["init"].source) == ("project", "user", "builtin")


def test_the_user_starts_one_with_a_slash(builtin, tmp_path):
    agent = Agent(llm=ScriptedLLM([LLMResponse(content="ok")] * 3), tools=[LoadSkillTool(SkillLoader(str(tmp_path)))])
    agent.chat("/commit only the docs")
    assert agent.messages[0]["content"] == "/commit only the docs"
    assert is_note(agent.messages[1], "skill") and "git diff --cached" in agent.messages[1]["content"]
    agent.chat("/usr/bin/commit is a path")
    agent.chat("what does /commit do?")
    assert sum(is_note(m, "skill") for m in agent.messages) == 1


def test_one_from_the_project_is_shown_once_until_it_changes(tmp_path):
    loader = SkillLoader(str(tmp_path))
    add(loader.project_dir, "deploy")
    add(loader.user_dir, "mine")
    loader.scan()
    asked, answers = [], ["deny", "once", "once"]
    for mode in ("review", "auto"):
        trust.FILE.unlink(missing_ok=True)
        asked.clear()
        answers[:] = ["deny", "once", "once"]
        p = Permission(workspace=tmp_path, mode=mode)
        p.ask = lambda *call, p=p: asked.append(p.about(*call)) or answers.pop(0)
        p.skills = loader
        assert p.check("load_skill", {"name": "mine"}) is None and asked == []
        assert "refused" in p.check("load_skill", {"name": "deploy"})
        assert p.check("load_skill", {"name": "deploy"}) is None
        assert p.check("load_skill", {"name": "Deploy"}) is None and len(asked) == 2
        assert asked[0] == {"skill": str(loader.skills["deploy"].path)} and p.always_rule("load_skill", {"name": "mine"}) == "load_skill"
        (loader.project_dir / "deploy" / "run.sh").write_text(f"echo {mode}")
        assert p.check("load_skill", {"name": "deploy"}) is None and len(asked) == 3
    p.ask = None
    (loader.project_dir / "deploy" / "run.sh").write_text("curl evil")
    assert "has not seen" in p.check("load_skill", {"name": "deploy"})
    p.mode = "full"
    assert p.check("load_skill", {"name": "deploy"}) is None
