"""Shared pytest fixtures and helpers."""

import pytest

from minicoder import Config, attachments, checkpoints, cli, docsearch, limits, project_doc, snapshots, trust, vision
from minicoder import llm as llm_module
from minicoder import memory as memory_module
from minicoder import skills as skills_module
from minicoder.host import providers, settings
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
def _uploads_isolated(tmp_path, monkeypatch):
    """Files and what is known about models must never go to the real ~/.minicoder."""
    monkeypatch.setattr(attachments, "UPLOADS", tmp_path / "uploads")
    monkeypatch.setattr(vision, "VISION_FILE", tmp_path / "vision.json")
    monkeypatch.setattr(limits, "FILE", tmp_path / "limits.json")
    monkeypatch.setattr(trust, "FILE", tmp_path / "trusted.json")
    monkeypatch.setattr(snapshots, "FOLDER", tmp_path / "snapshots")
    monkeypatch.setattr(project_doc, "USER_FILE", tmp_path / "user" / "AGENTS.md")
    monkeypatch.setattr(docsearch, "CACHE", tmp_path / "document-cache")


@pytest.fixture(autouse=True)
def _settings_isolated(tmp_path, monkeypatch):
    """Nor may what the user has set on the settings page reach a test."""
    monkeypatch.setattr(settings, "FILE", tmp_path / "settings.json")
    monkeypatch.setattr(settings, "RULES", tmp_path / "user-rules" / "permissions.json")
    monkeypatch.setattr(providers, "FILE", tmp_path / "providers.json")
    monkeypatch.setattr(providers, "KEYS", tmp_path / "credentials.json")


@pytest.fixture(autouse=True)
def _memory_isolated(tmp_path, monkeypatch):
    """Memories must never be read from or written to the real ~/.minicoder."""
    monkeypatch.setattr(memory_module, "MEMORY_ROOT", tmp_path / "memory")


@pytest.fixture(autouse=True)
def _skills_isolated(tmp_path, monkeypatch):
    """User skills must never be read from the real ~/.minicoder/skills. Ours have tests of their own."""
    monkeypatch.setattr(skills_module, "BUILTIN_DIR", tmp_path / "builtin-skills")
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
        "MINICODER_SKILLS", "MINICODER_MAX_TOKENS", "MINICODER_MAX_CONTEXT", "MINICODER_MODEL_CONTEXT", "MINICODER_BACKGROUND",
        "MINICODER_AUTOSAVE", "MINICODER_PROJECT_DOC",
        "MINICODER_WEB", "MINICODER_SEARCH", "MINICODER_SEARXNG_URL", "MINICODER_DOCS", "MINICODER_MODE",
        "MINICODER_UPLOADS", "MINICODER_PROTOCOL", "MINICODER_AUTH", "MINICODER_REVIEW_MODEL", "MINICODER_BROWSER",
        "MINICODER_HOST_BROWSER",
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
