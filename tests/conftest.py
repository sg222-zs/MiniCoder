"""Shared pytest fixtures and helpers."""

import pytest

from minicoder import attachments, checkpoints, docsearch, limits, project_doc, searchsource, snapshots, start, trust, vision
from minicoder import memory as memory_module
from minicoder import skills as skills_module
from minicoder.host import providers, settings
from minicoder.tools import ALL_TOOLS


@pytest.fixture(autouse=True)
def _checkpoints_isolated(tmp_path, monkeypatch):
    """Checkpoint persistence must never touch the real ~/.minicoder."""
    monkeypatch.setattr(checkpoints, "CHECKPOINTS_FILE", tmp_path / "checkpoints.json")
    monkeypatch.setattr(checkpoints, "_sessions", None)
    checkpoints.clear()
    yield
    checkpoints.clear()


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


REAL_PROBE = searchsource.probe  # for the tests of it


@pytest.fixture(autouse=True)
def _search_probe_isolated(tmp_path, monkeypatch):
    """The host finds out which search a model service has, over the network. Not in tests:
    there it learns nothing, unless a test puts its own probe in place."""
    monkeypatch.setattr(searchsource, "FILE", tmp_path / "search.json")
    monkeypatch.setattr(searchsource, "probe", lambda *args: None)
    monkeypatch.setenv("MINICODER_SEARCH_PROBE", "0")  # for hosts in processes of their own


@pytest.fixture(autouse=True)
def _settings_isolated(tmp_path, monkeypatch):
    """Nor may what the user has set on the settings page reach a test."""
    monkeypatch.setattr(settings, "FILE", tmp_path / "settings.json")
    monkeypatch.setattr(settings, "RULES", tmp_path / "user-rules" / "permissions.json")
    monkeypatch.setattr(providers, "FILE", tmp_path / "providers.json")


@pytest.fixture(autouse=True)
def _memory_isolated(tmp_path, monkeypatch):
    """Memories must never be read from or written to the real ~/.minicoder."""
    monkeypatch.setattr(memory_module, "MEMORY_ROOT", tmp_path / "memory")


@pytest.fixture(autouse=True)
def _skills_isolated(tmp_path, monkeypatch):
    """User skills must never be read from the real ~/.minicoder/skills. Ours have tests of their own."""
    monkeypatch.setattr(skills_module, "BUILTIN_DIR", tmp_path / "builtin-skills")
    monkeypatch.setattr(skills_module, "USER_SKILLS_DIR", tmp_path / "user-skills")
    monkeypatch.setattr(skills_module, "USER_AGENTS_DIR", tmp_path / "user-agents-skills")


@pytest.fixture(autouse=True)
def _permissions_isolated(tmp_path, monkeypatch):
    """Rules must never be read from or written to the real ~/.minicoder."""
    monkeypatch.setattr(start, "DEFAULT_STORE", tmp_path / "permissions.json")


@pytest.fixture(autouse=True)
def _sandbox_env_isolated(monkeypatch):
    """Feature switches exported in the developer's shell must not leak into
    tests (e.g. MINICODER_SANDBOX would make engine tests try to start Docker)."""
    for name in (
        "MINICODER_SANDBOX", "MINICODER_SANDBOX_IMAGE", "MINICODER_SANDBOX_NETWORK",
        "MINICODER_CODE_SEARCH", "MINICODER_REPO_MAP",
        "MINICODER_GOAL_MAX_BLOCKS", "MINICODER_JUDGE_MODEL", "MINICODER_MEMORY",
        "MINICODER_SKILLS", "MINICODER_MAX_TOKENS", "MINICODER_MAX_CONTEXT", "MINICODER_MODEL_CONTEXT", "MINICODER_BACKGROUND",
        "MINICODER_AUTOSAVE", "MINICODER_PROJECT_DOC",
        "MINICODER_WEB", "MINICODER_SEARCH", "MINICODER_SEARXNG_URL", "MINICODER_DOCS", "MINICODER_MODE",
        "MINICODER_UPLOADS", "MINICODER_PROTOCOL", "MINICODER_AUTH", "MINICODER_REVIEW_MODEL", "MINICODER_BROWSER",
        "MINICODER_HOST_BROWSER", "MINICODER_SEARCH_SOURCE",
    ):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def _headless_browser(monkeypatch):
    """No windows on the developer's screen. Inherited by the engines the tests start."""
    monkeypatch.setenv("MINICODER_BROWSER_WINDOW", "0")


@pytest.fixture(autouse=True)
def _no_local_sandbox(monkeypatch):
    """Engines built in the test process must not depend on what this machine offers.
    Those that start a real engine process do get its sandbox, if there is one."""
    monkeypatch.setattr(start, "start_local_sandbox", lambda permission: None)


def get_tool(name: str):
    """Look up a tool by name."""
    for t in ALL_TOOLS:
        if t.name == name:
            return t
    return None


def build_agent(monkeypatch, **env):
    """The agent that an engine process would serve, built here with these variables (start.build)."""
    monkeypatch.setenv("OPENAI_API_KEY", "test")
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(start, "load_servers", lambda cwd: ([], []))
    agent, _runners, _uploads = start.build(start.Config.from_env(), "session_test")
    return agent
