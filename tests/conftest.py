"""Shared pytest fixtures and helpers."""

import pytest

from corecoder import Config, checkpoints, cli
from corecoder import llm as llm_module
from corecoder import memory as memory_module
from corecoder import skills as skills_module
from corecoder.tools import ALL_TOOLS


@pytest.fixture(autouse=True)
def _checkpoints_isolated(tmp_path, monkeypatch):
    """Checkpoint persistence must never touch the real ~/.corecoder."""
    monkeypatch.setattr(checkpoints, "CHECKPOINTS_FILE", tmp_path / "checkpoints.json")
    checkpoints.clear()
    yield
    checkpoints.clear()


@pytest.fixture(autouse=True)
def _pricing_isolated(tmp_path, monkeypatch):
    """Cost estimates must never read the real ~/.corecoder/pricing.json."""
    monkeypatch.setattr(llm_module, "PRICING_FILE", tmp_path / "pricing.json")


@pytest.fixture(autouse=True)
def _memory_isolated(tmp_path, monkeypatch):
    """Memories must never be read from or written to the real ~/.corecoder."""
    monkeypatch.setattr(memory_module, "MEMORY_ROOT", tmp_path / "memory")


@pytest.fixture(autouse=True)
def _skills_isolated(tmp_path, monkeypatch):
    """User skills must never be read from the real ~/.corecoder/skills."""
    monkeypatch.setattr(skills_module, "USER_SKILLS_DIR", tmp_path / "user-skills")


@pytest.fixture(autouse=True)
def _sandbox_env_isolated(monkeypatch):
    """Feature switches exported in the developer's shell must not leak into
    tests (e.g. CORECODER_SANDBOX would make CLI tests try to start Docker)."""
    for name in (
        "CORECODER_SANDBOX", "CORECODER_SANDBOX_IMAGE", "CORECODER_SANDBOX_NETWORK",
        "CORECODER_CODE_SEARCH", "CORECODER_REPO_MAP",
        "CORECODER_GOAL_MAX_BLOCKS", "CORECODER_JUDGE_MODEL", "CORECODER_MEMORY",
        "CORECODER_SKILLS", "CORECODER_SAFE_PARALLEL", "CORECODER_BACKGROUND",
        "CORECODER_AUTOSAVE", "CORECODER_PROJECT_DOC",
    ):
        monkeypatch.delenv(name, raising=False)


def get_tool(name: str):
    """Look up a tool by name."""
    for t in ALL_TOOLS:
        if t.name == name:
            return t
    return None


def repl_with(monkeypatch, agent, inputs, config=None):
    """Drive the real REPL with a scripted list of inputs. Returns the config in use."""
    it = iter(inputs)
    monkeypatch.setattr(cli, "pt_prompt", lambda *a, **k: next(it))
    config = config or Config.from_env()
    cli._repl(agent, config)
    return config
