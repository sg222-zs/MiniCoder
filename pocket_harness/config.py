"""Configuration - env vars and defaults."""

import contextlib
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path

from .effort import LEVELS, choice
from .permissions import MODES

API_KEYS = ("MINICODER_API_KEY", "OPENAI_API_KEY", "DEEPSEEK_API_KEY")
# what a .env may set: settings and keys of model services, not LD_PRELOAD or PATH
_DOTENV_NAMES = re.compile(r"(MINICODER|OPENAI)_|\w+_API_")
# ... and of those, not the one that decides what needs the user's approval
_DOTENV_REFUSED = {"MINICODER_MODE", "MINICODER_MXC"}


def _load_dotenv():
    """Load .env from cwd, walking up to home dir.

    The file comes with the project, and commands and edits that nobody was
    asked about may have written it. So it can configure, but it can neither
    lift the permissions nor send a key that is not its own somewhere else."""
    from dotenv import dotenv_values

    # search cwd first, then parent dirs up to ~
    env_path = Path(".env")
    if not env_path.exists():
        cur = Path.cwd()
        home = Path.home()
        while cur != home and cur != cur.parent:
            candidate = cur / ".env"
            if candidate.exists():
                env_path = candidate
                break
            cur = cur.parent
    own_key = any(name.endswith("_API_KEY") for name in os.environ)  # from the user's environment
    for name, value in dotenv_values(env_path).items():
        if value is None or name in os.environ or name in _DOTENV_REFUSED or not _DOTENV_NAMES.match(name):
            continue
        if own_key and name.endswith(("_BASE", "_URL")):
            print(f"Ignored {name} in {env_path}: your API key comes from the environment, "
                  "so the address it is sent to must come from there too.", file=sys.stderr)
            continue
        os.environ[name] = value


def _choice(name: str, default: str, allowed: tuple[str, ...]) -> str:
    value = (os.getenv(name) or default).strip().lower()
    if value not in allowed:
        raise ValueError(f"{name} must be one of: {', '.join(allowed)}")
    return value


def _level(name: str) -> str:
    level = choice(os.getenv(name) or "")
    if level not in ("", *LEVELS):
        raise ValueError(f"{name} must be one of: {', '.join(LEVELS)}")
    return level


def _whole(name: str, default: int, least: int = 1) -> int:
    raw = (os.getenv(name) or "").strip()
    if not raw:
        return default
    with contextlib.suppress(ValueError):
        if (value := int(raw)) >= least:
            return value
    raise ValueError(f"{name} must be a {'positive' if least else 'non-negative'} integer")


def _flag(name: str) -> bool:
    return (os.getenv(name) or "").strip().lower() in ("1", "true", "yes", "on")


@dataclass
class Config:
    model: str = "gpt-5.5"
    api_key: str = ""
    base_url: str | None = None
    # how long one reply may be, and how long in a second try if a tool call did not fit
    max_tokens: int = 32_000
    larger_output: int | None = 64_000
    temperature: float = 0.0
    effort: str = ""  # how long the model thinks, see effort.py. "": nothing was chosen
    max_context_tokens: int = 512_000  # or what the model takes, if that is less
    model_context: int | None = None  # what it takes, if the user knows. None: the service will tell, see limits.py
    provider: str = "openai"
    # how the service is spoken to, and how it wants to see the key
    protocol: str = "openai"  # openai | anthropic
    auth: str = "bearer"  # bearer | x-api-key
    fallback_models: tuple[str, ...] = ()
    # A, N: what confines bash. "auto": what the operating system offers
    sandbox: str = "auto"  # auto | docker | off
    sandbox_image: str = "python:3.12-slim"
    sandbox_network: str = "none"  # none | bridge
    # C: retrieval-based code search and the optional repository map
    code_search: bool = False
    repo_map: bool = False
    # D: goal loop (the goal itself comes from start.new_goal)
    goal_max_blocks: int = 5  # consecutive "not yet" verdicts before handing back
    judge_model: str | None = None  # None: the judge reuses the main model
    review_model: str | None = None  # judges the actions of auto mode, see review.py. None: the main model
    executor_model: str | None = None  # carries out what the main model plans, see orchestrator.py. None: nobody does
    # B: cross-session memory (recall and extract every turn). memory: the user's preferences, in
    # every project. project_memory: what the conversations of this project share (U7)
    memory: bool = False
    project_memory: bool = False
    # E: skills catalog in the system prompt, full SKILL.md via load_skill
    skills: bool = True
    disabled_skills: tuple = ()
    defer_tools: bool = True  # MCP tools and the browser's are loaded on demand, see tools/tool_search.py  # names the user has turned off on the settings page (U6e)
    # F: commands can go on beside the conversation, see background.py. Off: they are killed at their timeout
    background: bool = True
    # I: save the conversation after every turn, always under the same session ID
    autosave: bool = False
    # I: AGENTS.md from the git root down to cwd, in the system prompt
    project_doc: bool = False
    # K: web_fetch, and web_search if a search service is configured
    web: bool = False
    # auto: what the model service offers, see searchsource.py. search_source: what the host has found out
    search: str = "auto"  # auto | off | tavily | searxng
    search_source: str = ""  # api | server | none | "" (not known yet)
    searxng_url: str | None = None
    # T: browser_open and so on, a Chrome that the agent drives
    browser: bool = False
    browser_check: bool = True  # load its page again after changes, and tell the agent of new errors
    # computer: the programs on the user's desktop, see pocket_harness/computer
    computer: bool = False
    # K: read_document for PDF, Word and Excel files
    docs: bool = False
    # O: read_file opens pictures, read_document is there, messages take attachments
    uploads: bool = False
    # N: how often the user is asked, see permissions.py
    mode: str = "review"  # review | auto | full
    # Interactive clarifying questions & post-turn follow-up card
    ask_mode: str = "auto"  # auto | plan | off
    ask_timeout: int = 60  # seconds before auto-selecting safe default (0 = never)
    suggest_next: bool = True

    @classmethod
    def from_env(cls) -> "Config":
        # load .env if present (won't override existing env vars)
        _load_dotenv()
        # pick up common env vars automatically
        api_key = next((os.environ[name] for name in API_KEYS if os.getenv(name)), "")
        return cls(
            model=os.getenv("MINICODER_MODEL", "gpt-5.5"),
            api_key=api_key,
            # ours first, as for the key: the two belong together
            base_url=os.getenv("MINICODER_BASE_URL") or os.getenv("OPENAI_BASE_URL"),
            max_tokens=_whole("MINICODER_MAX_TOKENS", 32_000),
            # whoever sets a limit means it
            larger_output=None if (os.getenv("MINICODER_MAX_TOKENS") or "").strip() else 64_000,
            temperature=float(os.getenv("MINICODER_TEMPERATURE", "0")),
            effort=_level("MINICODER_EFFORT"),
            max_context_tokens=_whole("MINICODER_MAX_CONTEXT", 512_000),
            model_context=_whole("MINICODER_MODEL_CONTEXT", 0) or None,
            provider=os.getenv("MINICODER_PROVIDER", "openai"),
            protocol=(protocol := _choice("MINICODER_PROTOCOL", "openai", ("openai", "anthropic"))),
            auth=_choice("MINICODER_AUTH", "x-api-key" if protocol == "anthropic" else "bearer", ("bearer", "x-api-key")),
            fallback_models=tuple(
                model.strip()
                for model in os.getenv("MINICODER_FALLBACK_MODELS", "").split(",")
                if model.strip()
            ),
            sandbox=_choice("MINICODER_SANDBOX", "auto", ("auto", "docker", "off")),
            sandbox_image=os.getenv("MINICODER_SANDBOX_IMAGE") or "python:3.12-slim",
            # "host" is deliberately not offered: it would undo the isolation
            sandbox_network=_choice("MINICODER_SANDBOX_NETWORK", "none", ("none", "bridge")),
            code_search=_flag("MINICODER_CODE_SEARCH"),
            repo_map=_flag("MINICODER_REPO_MAP"),
            goal_max_blocks=_whole("MINICODER_GOAL_MAX_BLOCKS", 5),
            judge_model=(os.getenv("MINICODER_JUDGE_MODEL") or "").strip() or None,
            review_model=(os.getenv("MINICODER_REVIEW_MODEL") or "").strip() or None,
            executor_model=(os.getenv("MINICODER_EXECUTOR_MODEL") or "").strip() or None,
            memory=_flag("MINICODER_MEMORY"),
            project_memory=_flag("MINICODER_PROJECT_MEMORY"),
            skills=(os.getenv("MINICODER_SKILLS") or "1").strip() != "0",
            defer_tools=(os.getenv("MINICODER_DEFER_TOOLS") or "1").strip() != "0",
            disabled_skills=tuple(n.strip() for n in (os.getenv("MINICODER_DISABLED_SKILLS") or "").split(",") if n.strip()),
            background=(os.getenv("MINICODER_BACKGROUND") or "1").strip() != "0",
            autosave=_flag("MINICODER_AUTOSAVE"),
            project_doc=_flag("MINICODER_PROJECT_DOC"),
            web=_flag("MINICODER_WEB") if "MINICODER_WEB" in os.environ else _flag("MINICODER_BROWSER"),
            search=_choice("MINICODER_SEARCH", "auto", ("auto", "off", "tavily", "searxng")),
            search_source=(os.getenv("MINICODER_SEARCH_SOURCE") or "").strip(),
            searxng_url=(os.getenv("MINICODER_SEARXNG_URL") or "").strip() or None,
            browser=_flag("MINICODER_BROWSER"),
            computer=_flag("MINICODER_COMPUTER"),
            browser_check=os.getenv("MINICODER_BROWSER_CHECK", "1").strip() != "0",
            docs=_flag("MINICODER_DOCS"),
            uploads=_flag("MINICODER_UPLOADS"),
            mode=_choice("MINICODER_MODE", "review", MODES),
            ask_mode=_choice("MINICODER_ASK_MODE", "auto", ("auto", "plan", "off")),
            ask_timeout=_whole("MINICODER_ASK_TIMEOUT", 60, least=0),
            suggest_next=(os.getenv("MINICODER_SUGGEST_NEXT") or "1").strip() != "0",
        )
