"""Configuration - env vars and defaults."""

import math
import os
from dataclasses import dataclass
from pathlib import Path


def _load_dotenv():
    """Load .env from cwd, walking up to home dir."""
    from dotenv import load_dotenv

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
    load_dotenv(env_path, override=False)


def _optional_budget():
    raw = os.getenv("CORECODER_MAX_COST_USD")
    if raw is None or not raw.strip():
        return None
    try:
        value = float(raw)
    except ValueError as exc:
        raise ValueError("CORECODER_MAX_COST_USD must be a non-negative finite number") from exc
    if not math.isfinite(value) or value < 0:
        raise ValueError("CORECODER_MAX_COST_USD must be a non-negative finite number")
    return value


def _choice(name: str, default: str, allowed: tuple[str, ...]) -> str:
    value = (os.getenv(name) or default).strip().lower()
    if value not in allowed:
        raise ValueError(f"{name} must be one of: {', '.join(allowed)}")
    return value


def _positive_int(name: str, default: int) -> int:
    raw = (os.getenv(name) or "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be a positive integer") from exc
    if value < 1:
        raise ValueError(f"{name} must be a positive integer")
    return value


def _flag(name: str) -> bool:
    return (os.getenv(name) or "").strip().lower() in ("1", "true", "yes", "on")


@dataclass
class Config:
    model: str = "gpt-5.5"
    api_key: str = ""
    base_url: str | None = None
    max_tokens: int = 4096
    temperature: float = 0.0
    max_context_tokens: int = 128_000
    provider: str = "openai"
    fallback_models: tuple[str, ...] = ()
    max_cost_usd: float | None = None
    # A: where bash runs. "off" keeps the original host execution.
    sandbox: str = "off"  # off | docker
    sandbox_image: str = "python:3.12-slim"
    sandbox_network: str = "none"  # none | bridge
    # C: retrieval-based code search and the optional repository map
    code_search: bool = False
    repo_map: bool = False
    # D: goal loop (the goal itself comes from --goal or /goal)
    goal_max_blocks: int = 5  # consecutive "not yet" verdicts before handing back
    judge_model: str | None = None  # None: the judge reuses the main model
    # B: cross-session memory (recall every turn; extract only in the REPL)
    memory: bool = False
    # E: skills catalog in the system prompt, full SKILL.md via load_skill
    skills: bool = False
    # G: in a batch of tool calls, only neighbouring read-only ones run in parallel
    safe_parallel: bool = False
    # F: bash accepts run_in_background; results arrive as notices
    background: bool = False
    # I: save the conversation after every turn, always under the same session ID
    autosave: bool = False
    # I: AGENTS.md from the git root down to cwd, in the system prompt
    project_doc: bool = False

    @classmethod
    def from_env(cls) -> "Config":
        # load .env if present (won't override existing env vars)
        _load_dotenv()
        # pick up common env vars automatically
        api_key = (
            os.getenv("CORECODER_API_KEY")
            or os.getenv("OPENAI_API_KEY")
            or os.getenv("DEEPSEEK_API_KEY")
            or ""
        )
        return cls(
            model=os.getenv("CORECODER_MODEL", "gpt-5.5"),
            api_key=api_key,
            base_url=os.getenv("OPENAI_BASE_URL") or os.getenv("CORECODER_BASE_URL"),
            max_tokens=int(os.getenv("CORECODER_MAX_TOKENS", "4096")),
            temperature=float(os.getenv("CORECODER_TEMPERATURE", "0")),
            max_context_tokens=int(os.getenv("CORECODER_MAX_CONTEXT", "128000")),
            provider=os.getenv("CORECODER_PROVIDER", "openai"),
            fallback_models=tuple(
                model.strip()
                for model in os.getenv("CORECODER_FALLBACK_MODELS", "").split(",")
                if model.strip()
            ),
            max_cost_usd=_optional_budget(),
            sandbox=_choice("CORECODER_SANDBOX", "off", ("off", "docker")),
            sandbox_image=os.getenv("CORECODER_SANDBOX_IMAGE") or "python:3.12-slim",
            # "host" is deliberately not offered: it would undo the isolation
            sandbox_network=_choice("CORECODER_SANDBOX_NETWORK", "none", ("none", "bridge")),
            code_search=_flag("CORECODER_CODE_SEARCH"),
            repo_map=_flag("CORECODER_REPO_MAP"),
            goal_max_blocks=_positive_int("CORECODER_GOAL_MAX_BLOCKS", 5),
            judge_model=(os.getenv("CORECODER_JUDGE_MODEL") or "").strip() or None,
            memory=_flag("CORECODER_MEMORY"),
            skills=_flag("CORECODER_SKILLS"),
            safe_parallel=_flag("CORECODER_SAFE_PARALLEL"),
            background=_flag("CORECODER_BACKGROUND"),
            autosave=_flag("CORECODER_AUTOSAVE"),
            project_doc=_flag("CORECODER_PROJECT_DOC"),
        )
