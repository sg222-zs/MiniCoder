"""What the user sets on the settings page, and what it means for an engine.

A program that was started from an icon does not see the variables that a
terminal has, so there must be another way to set them. The page fills in
~/.minicoder/settings.json, and an engine gets each value as the variable that
the command line would use. A variable that is really there wins: whoever typed
`MINICODER_MODE=x minicoder-web` meant it. The page then says so (`fixed`).

The model service is different, see providers.py: what the environment says is one
of several to choose from. When the user has chosen another one, all of its
variables replace those of the environment. Taking the key from here and the
address from there would send a key to a stranger.
"""

import json
import os
import uuid
from pathlib import Path

from .. import project_doc
from . import projects, providers

FILE = Path.home() / ".minicoder" / "settings.json"
# not `full`: that asks for nothing, so it is chosen for one conversation at a time
MODES = ("review", "auto")
SWITCHES = {
    "web": "MINICODER_WEB", "memory": "MINICODER_MEMORY", "skills": "MINICODER_SKILLS",
    "background": "MINICODER_BACKGROUND", "code_search": "MINICODER_CODE_SEARCH",
    "browser": "MINICODER_BROWSER",
}
DEFAULTS = {"mode": "review", **dict.fromkeys(SWITCHES, False)}


def read() -> dict:
    """Every setting. One that is missing or makes no sense has its default."""
    try:
        stored = json.loads(FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return dict(DEFAULTS)
    values = dict(DEFAULTS)
    for name, value in stored.items() if isinstance(stored, dict) else ():
        if name in DEFAULTS:
            try:
                values[name] = _checked(name, value)
            except ValueError:
                pass
    return values


def save(changes: dict) -> None:
    """Raises ValueError or OSError with a text for the user."""
    if not isinstance(changes, dict) or not changes.keys() <= DEFAULTS.keys():
        raise ValueError("unknown setting")
    values = {**read(), **{name: _checked(name, value) for name, value in changes.items()}}
    _replace(FILE, json.dumps(values, ensure_ascii=False, indent=2) + "\n")


def _checked(name: str, value):
    if not isinstance(value, type(DEFAULTS[name])):
        raise ValueError(f"{name}: not a valid value")  # noqa: TRY004 -- one kind of error for callers
    if not isinstance(value, str):
        return value
    value = value.strip()
    if name == "mode" and value not in MODES:
        raise ValueError(f"mode must be one of: {', '.join(MODES)}")
    return value


def environment(service: dict | None = None) -> dict[str, str]:
    """The variables for an engine. They replace those that are there already.
    service: one of providers.py, with its key."""
    values = read()
    found = {"MINICODER_MODE": values["mode"], **{variable: "1" for name, variable in SWITCHES.items() if values[name]}}
    found = {name: value for name, value in found.items() if name not in os.environ}
    if service is None:  # none is left, so that of the environment must not be used either
        return found | dict.fromkeys(providers.KEY_NAMES, "")
    if service["id"] == providers.ENVIRONMENT:
        return found
    found |= {
        "MINICODER_API_KEY": service["key"] or "", "MINICODER_BASE_URL": service["endpoint"], "MINICODER_MODEL": service["model"],
        "MINICODER_PROTOCOL": service["protocol"], "MINICODER_AUTH": service["auth"], "MINICODER_PROVIDER": "openai",
    }
    if not service["key"]:  # or the engine would take one that belongs to another service
        found |= dict.fromkeys(providers.KEY_NAMES, "")
    return found


def describe() -> dict:
    """For the settings page: what holds, and which of it is not up to the page."""
    values, fixed = read(), {}
    for name, variable in {"mode": "MINICODER_MODE", **SWITCHES}.items():
        if variable in os.environ:
            fixed[name] = variable
            raw = os.environ[variable].strip()
            values[name] = raw.lower() in ("1", "true", "yes", "on") if name in SWITCHES else raw or DEFAULTS[name]
    return {"values": values, "fixed": fixed}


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
