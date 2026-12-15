"""Shared pytest fixtures and helpers."""

import pytest

from minicoder import Config, checkpoints, cli
from minicoder import llm as llm_module
from minicoder import memory as memory_module
from minicoder import skills as skills_module
from minicoder.tools import ALL_TOOLS


@pytest.fixture(autouse=True)
def _checkpoints_isolated(tmp_path, monkeypatch):
    """Checkpoint persistence must never touch the real ~/.minicoder."""
    monkeypatch.setattr(checkpoints, "CHECKPOINTS_FILE", tmp_path / "checkpoints.json")
    checkpoints.clear()
    yield
    checkpoints.clear()


@pytest.fixture(autouse=True)
def _pricing_isolated(tmp_path, monkeypatch):
    """Cost estimates must never read the real ~/.minicoder/pricing.json."""
    monkeypatch.setattr(llm_module, "PRICING_FILE", tmp_path / "pricing.json")


@pytest.fixture(autouse=True)
def _memory_isolated(tmp_path, monkeypatch):
    """Memories must never be read from or written to the real ~/.minicoder."""
    monkeypatch.setattr(memory_module, "MEMORY_ROOT", tmp_path / "memory")


@pytest.fixture(autouse=True)
def _skills_isolated(tmp_path, monkeypatch):
    """User skills must never be read from the real ~/.minicoder/skills."""
    monkeypatch.setattr(skills_module, "USER_SKILLS_DIR", tmp_path / "user-skills")


@pytest.fixture(autouse=True)
def _permissions_isolated(tmp_path, monkeypatch):
    """Rules must never be read from or written to the real ~/.minicoder."""
    monkeypatch.setattr(cli, "DEFAULT_STORE", tmp_path / "permissions.json")


@pytest.fixture(autouse=True)
def _sandbox_env_isolated(monkeypatch):
    """Feature switches exported in the developer's shell must not leak into
    tests (e.g. MINICODER_SANDBOX would make CLI tests try to start Docker)."""
    for name in (
        "MINICODER_SANDBOX", "MINICODER_SANDBOX_IMAGE", "MINICODER_SANDBOX_NETWORK",
        "MINICODER_CODE_SEARCH", "MINICODER_REPO_MAP",
        "MINICODER_GOAL_MAX_BLOCKS", "MINICODER_JUDGE_MODEL", "MINICODER_MEMORY",
        "MINICODER_SKILLS", "MINICODER_SAFE_PARALLEL", "MINICODER_BACKGROUND",
        "MINICODER_AUTOSAVE", "MINICODER_PROJECT_DOC",
        "MINICODER_WEB", "MINICODER_SEARCH", "MINICODER_SEARXNG_URL", "MINICODER_DOCS", "MINICODER_MODE",
    ):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def _no_local_sandbox(monkeypatch):
    """In-process CLI tests must not depend on what this machine offers. Those
    that start a real minicoder do get its sandbox, if there is one."""
    monkeypatch.setattr(cli, "_start_local_sandbox", lambda permission: None)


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
