"""What the user sets on the settings page, and what it means for an engine.

A program that was started from an icon does not see the variables that a
terminal has, so there must be another way to set them. The page fills in
~/.minicoder/settings.json, and an engine gets each value as the variable that
the command line would use. A variable that is really there wins: whoever typed
`MINICODER_MODE=x` before starting the program meant it. The page then says so (`fixed`).

The model service is different, see providers.py: what the environment says is one
of several to choose from. When the user has chosen another one, all of its
variables replace those of the environment. Taking the key from here and the
address from there would send a key to a stranger.
"""

import json
import os
import threading
import uuid
from pathlib import Path

from .. import permissions, project_doc
from ..effort import LEVELS, choice
from . import projects, providers

FILE = Path.home() / ".minicoder" / "settings.json"
RULES = permissions.DEFAULT_STORE
# not `full`: that asks for nothing, so it is chosen for one conversation at a time
MODES = ("review", "auto")
ASK_MODES = ("auto", "plan", "off")
ASK_TIMEOUTS = (0, 30, 60, 180)
SWITCHES = {
    "web": "MINICODER_WEB", "memory": "MINICODER_MEMORY", "skills": "MINICODER_SKILLS",
    "background": "MINICODER_BACKGROUND", "code_search": "MINICODER_CODE_SEARCH",
    "browser": "MINICODER_BROWSER", "browser_check": "MINICODER_BROWSER_CHECK", "browser_window": "MINICODER_BROWSER_WINDOW",
    "suggest_next": "MINICODER_SUGGEST_NEXT", "computer": "MINICODER_COMPUTER", "computer_guard": "MINICODER_COMPUTER_GUARD",
}
VARIABLES = {
    "search": "MINICODER_SEARCH", "mode": "MINICODER_MODE", "max_context": "MINICODER_MAX_CONTEXT",
    "disabled_skills": "MINICODER_DISABLED_SKILLS", "disabled_plugins": "MINICODER_DISABLED_PLUGINS", "ask_mode": "MINICODER_ASK_MODE",
    "ask_timeout": "MINICODER_ASK_TIMEOUT", **SWITCHES,
}
DEFAULTS = {
    "search": "auto", "mode": "auto", "max_context": 512_000, "ask_mode": "auto", "ask_timeout": 60,
    **dict.fromkeys(SWITCHES, False), "skills": True, "background": True, "browser_check": True, "suggest_next": True, "efforts": {},
    "disabled_skills": [], "disabled_plugins": [],
}
CONTEXT = (16_000, 2_000_000)  # tokens. With less there is no room for the tools and a few files


def _stored() -> dict:
    """Every setting. One that is missing or makes no sense has its default."""
    try:
        stored = json.loads(FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return stored if isinstance(stored, dict) else {}


def read() -> dict:
    stored = _stored()
    values = dict(DEFAULTS)
    for name, value in stored.items():
        if name in DEFAULTS:
            try:
                values[name] = _checked(name, value)
            except ValueError:
                pass
    if "web" not in stored:
        values["web"] = os.environ.get("MINICODER_BROWSER", str(values["browser"])).lower() in ("1", "true", "yes", "on")
    return values


_lock = threading.Lock()  # between reading and writing the file


def save(changes: dict) -> None:
    """Raises ValueError or OSError with a text for the user."""
    if not isinstance(changes, dict) or not changes.keys() <= DEFAULTS.keys():
        raise ValueError("unknown setting")
    with _lock:
        values = {**read(), **{name: _checked(name, value) for name, value in changes.items()}}
        # only what is different, so that a default that changes later reaches everybody who has not chosen
        values = {name: value for name, value in values.items() if value != DEFAULTS[name]}
        # Preserve explicit opt-out even when False is the static default.
        old = _stored()
        if "web" in changes or "web" in old:
            values["web"] = changes.get("web", old.get("web"))
        else:
            values.pop("web", None)
        _replace(FILE, json.dumps(values, ensure_ascii=False, indent=2) + "\n")


def _checked(name: str, value):
    if type(value) is not type(DEFAULTS[name]):  # True is an int, too
        raise ValueError(f"{name}: not a valid value")
    if name == "efforts":
        value = {m: choice(e) if isinstance(e, str) else e for m, e in value.items()}
        if not all(isinstance(m, str) and e in LEVELS for m, e in value.items()):
            raise ValueError("efforts: not a valid value")
    if name in ("disabled_skills", "disabled_plugins"):
        if not all(isinstance(n, str) and n.strip() and "," not in n for n in value):
            raise ValueError(f"{name}: a list of names")
        return sorted({n.strip() for n in value})
    if name == "max_context" and not CONTEXT[0] <= value <= CONTEXT[1]:
        raise ValueError(f"max_context must be between {CONTEXT[0]} and {CONTEXT[1]}")
    if name == "ask_timeout" and value not in ASK_TIMEOUTS:
        raise ValueError(f"ask_timeout must be one of: {', '.join(map(str, ASK_TIMEOUTS))}")
    if not isinstance(value, str):
        return value
    value = value.strip()
    if name == "search" and value not in ("auto", "off", "tavily", "searxng"):
        raise ValueError("unknown search service")
    if name == "mode" and value not in MODES:
        raise ValueError(f"mode must be one of: {', '.join(MODES)}")
    if name == "ask_mode" and value not in ASK_MODES:
        raise ValueError(f"ask_mode must be one of: {', '.join(ASK_MODES)}")
    return value


def environment(service: dict | None = None) -> dict[str, str]:
    """The variables for an engine. They replace those that are there already.
    service: one of providers.py, with its key."""
    values = read()
    found = {"MINICODER_MODE": values["mode"], **{variable: "1" if values[name] else "0" for name, variable in SWITCHES.items() if values[name] != DEFAULTS[name] or values[name]}}
    if values["browser"] or "MINICODER_BROWSER" in os.environ:
        found["MINICODER_WEB"] = "1" if values["web"] else "0"
    found["MINICODER_SEARCH"] = values["search"]  # also "off": the engine's own default is auto
    if values["ask_mode"] != DEFAULTS["ask_mode"]:
        found["MINICODER_ASK_MODE"] = values["ask_mode"]
    if values["ask_timeout"] != DEFAULTS["ask_timeout"]:
        found["MINICODER_ASK_TIMEOUT"] = str(values["ask_timeout"])
    if values["max_context"] != DEFAULTS["max_context"]:
        found["MINICODER_MAX_CONTEXT"] = str(values["max_context"])
    if values["disabled_skills"]:
        found["MINICODER_DISABLED_SKILLS"] = ",".join(values["disabled_skills"])
    if values["disabled_plugins"]:
        found["MINICODER_DISABLED_PLUGINS"] = ",".join(values["disabled_plugins"])
    found = {name: value for name, value in found.items() if name not in os.environ}
    if service is None:  # none is left, so that of the environment must not be used either
        return found | dict.fromkeys(providers.KEY_NAMES, "")
    if service["id"] == providers.ENVIRONMENT:
        return found
    found |= {
        "MINICODER_API_KEY": service["key"] or "", "MINICODER_BASE_URL": service["endpoint"], "MINICODER_MODEL": service["model"],
        "MINICODER_PROTOCOL": service["protocol"], "MINICODER_AUTH": service["auth"], "MINICODER_PROVIDER": "openai",
        "MINICODER_MODEL_CONTEXT": str(service.get("context") or ""),
    }
    if not service["key"]:  # or the engine would take one that belongs to another service
        found |= dict.fromkeys(providers.KEY_NAMES, "")
    return found


def describe() -> dict:
    """For the settings page: what holds, and which of it is not up to the page."""
    values, fixed = read(), {}
    for name, variable in VARIABLES.items():
        if variable in os.environ:
            fixed[name] = variable
            raw = os.environ[variable].strip()
            if name in SWITCHES:  # those that are on by default need a 0 to be off, see config.py
                values[name] = raw != "0" if DEFAULTS[name] else raw.lower() in ("1", "true", "yes", "on")
            elif name == "max_context":
                values[name] = int(raw) if raw.isdecimal() else DEFAULTS[name]
            elif name == "ask_timeout":
                values[name] = int(raw) if raw.isdecimal() and int(raw) in ASK_TIMEOUTS else DEFAULTS[name]
            elif name == "disabled_skills":
                values[name] = [n.strip() for n in raw.split(",") if n.strip()]
            else:
                values[name] = raw or DEFAULTS[name]
    return {"values": values, "fixed": fixed, "searchAvailable": [
        service for service, key in (("tavily", "TAVILY_API_KEY"), ("searxng", "MINICODER_SEARXNG_URL"))
        if os.getenv(key, "").strip()]}


# -- permission rules ----------------------------------------------------------------------


def rules() -> dict:
    """What the user has allowed or forbidden for good. They hold for every project."""
    file = RULES
    try:
        parsed = permissions._parse_rules(permissions._read_store(file))
    except (OSError, ValueError) as e:
        return {"path": str(file), "problem": str(e), "rules": {kind: [] for kind in permissions.KINDS}}
    return {"path": str(file), "problem": None, "rules": {kind: [str(r) for r in found] for kind, found in parsed.items()}}


def remove_rule(kind: str, rule: str) -> None:
    file = RULES
    store = permissions._read_store(file)
    permissions._parse_rules(store)  # one that we do not understand is not for us to write
    if kind not in permissions.KINDS:
        raise ValueError(f"unknown kind of rule {kind!r}")
    for key in (kind, *(["always"] if kind == "allow" else [])):  # `always`: from older versions
        if key in store:
            store[key] = [r for r in store[key] if not isinstance(r, str) or str(permissions.Rule.parse(r)) != rule]
    _replace(file, json.dumps(store, indent=2, ensure_ascii=False) + "\n")


# -- AGENTS.md ---------------------------------------------------------------------------


def instructions(project: str | None = None) -> dict:
    """The rules for every project, and those of this one."""
    return {"user": _document(project_doc.USER_FILE),
            "project": _document(_project_file(project)) if project else None}


def save_instructions(text: str, project: str | None = None) -> None:
    if not isinstance(text, str):
        raise ValueError("text must be a string")  # noqa: TRY004
    file = _project_file(project) if project else project_doc.USER_FILE
    if not text and not file.exists():
        return
    # through a link, if it is one: CLAUDE.md is often the real file
    _replace(Path(os.path.realpath(file)), text)


def _project_file(project: str) -> Path:
    folder = Path(projects.resolve_folder(project))
    file = folder / project_doc.FILENAME
    if not Path(os.path.realpath(file)).is_relative_to(folder):
        raise ValueError(f"{file} is a link to somewhere else")
    return file


def _document(file: Path) -> dict:
    try:
        text = file.read_text(encoding="utf-8", errors="strict")
    except FileNotFoundError:
        text = ""
    except UnicodeDecodeError as e:
        raise ValueError(f"{file} is not a UTF-8 text") from e
    return {"path": str(file), "text": text}


def _replace(file: Path, text: str) -> None:
    file.parent.mkdir(parents=True, exist_ok=True)
    temporary = file.with_name(f".{file.name}.{uuid.uuid4().hex}.tmp")
    try:
        temporary.write_text(text, encoding="utf-8")
        if file.exists():
            temporary.chmod(file.stat().st_mode & 0o777)
        os.replace(temporary, file)
    finally:
        temporary.unlink(missing_ok=True)
