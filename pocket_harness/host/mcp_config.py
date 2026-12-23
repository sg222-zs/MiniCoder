"""The MCP servers on the settings page (U6e): the user's ~/.minicoder/mcp.json, and a project's .mcp.json.

The page writes only the user's file. A project's file belongs to its repository: the user
can agree to it (trust.py), and then its servers start, but nothing here changes it. What a
server is doing (connected, failed and why, its tools) is not known here: only an engine
knows, and says so in its event ready, see mcp.py.

What can be pasted is what Claude Code and Cursor write, {"mcpServers": {"name": {...}}},
or the inside of that, {"name": {...}}.
"""

import json
import os
import re
from pathlib import Path

from .. import mcp, trust
from ..skills import project_root

NAME = re.compile(r"^[A-Za-z0-9_-]{1,64}$")  # it becomes part of the tool names, mcp__<name>__<tool>
KEYS = {"command", "args", "env", "url", "headers", "enabled", "disabled_tools", "alwaysLoad", "type", "cwd", "description"}


def check(name: str, spec: dict) -> dict:
    """The server as it is written, or ValueError with a text for the user."""
    if not isinstance(name, str) or not NAME.match(name):
        raise ValueError("a server's name has 1 to 64 letters, digits, - and _")
    if not isinstance(spec, dict):
        raise ValueError(f"{name}: not an object")  # noqa: TRY004 -- the Host says a ValueError to the user
    url, command = spec.get("url"), spec.get("command")
    if (url is None) == (command is None):
        raise ValueError(f"{name}: give either a command or a url")
    if command is not None and (not isinstance(command, str) or not command.strip()):
        raise ValueError(f"{name}: the command is empty")
    if url is not None and (not isinstance(url, str) or not url.startswith(("http://", "https://"))):
        raise ValueError(f"{name}: the url begins with http:// or https://")
    if not isinstance(spec.get("args", []), list) or not all(isinstance(a, str) for a in spec.get("args", [])):
        raise ValueError(f"{name}: args is a list of texts")
    for key in ("env", "headers"):
        value = spec.get(key, {})
        if not isinstance(value, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in value.items()):
            raise ValueError(f"{name}: {key} maps names to texts")
    if not isinstance(spec.get("disabled_tools", []), list):
        raise ValueError(f"{name}: disabled_tools is a list of tool names")  # noqa: TRY004
    for key in ("enabled", "alwaysLoad"):
        if key in spec and not isinstance(spec[key], bool):
            raise ValueError(f"{name}: {key} is true or false")
    return {k: v for k, v in spec.items() if k in KEYS}


def _project_file(project: str | None) -> Path | None:
    return project_root(project) / mcp.PROJECT_FILE if project else None


def describe(project: str | None) -> dict:
    """{"user": {"file", "servers"}, "project": {"file", "servers", "trusted"} or None, "problems"}"""
    problems = []
    try:
        user = mcp.read_config(mcp.CONFIG_FILE)
    except ValueError as e:
        user, problems = {}, [str(e)]
    found = None
    file = _project_file(project)
    if file is not None and file.is_file():
        try:
            servers = mcp.read_config(file)
            found = {"file": str(file), "servers": servers, "trusted": trust.known(file)}
        except ValueError as e:
            problems.append(str(e))
    return {"user": {"file": str(mcp.CONFIG_FILE), "servers": user}, "project": found, "problems": problems}


def _write(servers: dict) -> None:
    """The user's file, with whatever else is in it kept."""
    try:
        data = json.loads(mcp.CONFIG_FILE.read_text(encoding="utf-8"))
        data = data if isinstance(data, dict) else {}
    except FileNotFoundError:
        data = {}
    except (OSError, ValueError) as e:
        raise ValueError(f"cannot read {mcp.CONFIG_FILE}, so it is left as it is: {e}") from e
    data["mcpServers"] = servers
    mcp.CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    staged = mcp.CONFIG_FILE.with_suffix(f".{os.getpid()}.tmp")
    staged.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if os.name != "nt":
        staged.chmod(0o600)  # headers and env may hold tokens
    os.replace(staged, mcp.CONFIG_FILE)


def save(name: str, spec: dict, old_name: str | None = None) -> None:
    """Add a server, or change one (renamed from old_name)."""
    servers = dict(mcp.read_config(mcp.CONFIG_FILE))
    spec = check(name, spec)
    if name != old_name and name in servers:
        raise ValueError(f"there is a server called {name} already")
    servers.pop(old_name, None)
    servers[name] = spec
    _write(servers)


def change(name: str, **fields) -> None:
    """enabled, disabled_tools, alwaysLoad of one server of the user's."""
    servers = dict(mcp.read_config(mcp.CONFIG_FILE))
    if name not in servers:
        raise ValueError(f"no server called {name} in {mcp.CONFIG_FILE}")
    spec = dict(servers[name])
    for key, value in fields.items():
        if key not in ("enabled", "disabled_tools", "alwaysLoad"):
            raise ValueError(f"cannot change {key} here")
        default = {"enabled": True, "disabled_tools": [], "alwaysLoad": False}[key]
        if value == default:
            spec.pop(key, None)  # the file stays as short as it was
        else:
            spec[key] = value
    servers[name] = check(name, spec)
    _write(servers)


def remove(name: str) -> None:
    servers = dict(mcp.read_config(mcp.CONFIG_FILE))
    if servers.pop(name, None) is None:
        raise ValueError(f"no server called {name}")
    _write(servers)


def parse(text: str) -> dict[str, dict]:
    """The servers in what was pasted, checked, and with new names. Raises ValueError."""
    try:
        data = json.loads(text)
    except ValueError as e:
        raise ValueError(f"this is not JSON: {e}") from e
    if isinstance(data, dict) and isinstance(data.get("mcpServers"), dict):
        data = data["mcpServers"]
    if not isinstance(data, dict) or not data or "command" in data or "url" in data:
        raise ValueError('paste {"mcpServers": {"name": {...}}}, or {"name": {...}}: a server needs a name')
    servers = dict(mcp.read_config(mcp.CONFIG_FILE))
    checked = {name: check(name, spec) for name, spec in data.items()}
    if taken := sorted(checked.keys() & servers.keys()):
        raise ValueError(f"there are servers with these names already: {', '.join(taken)}")
    return checked


def add(servers: dict[str, dict]) -> None:
    _write({**mcp.read_config(mcp.CONFIG_FILE), **servers})


def paste(text: str) -> list[str]:
    """Add what was pasted. Returns the names. Nothing is added if one of them is wrong, or taken."""
    checked = parse(text)
    add(checked)
    return list(checked)


def agree(project: str) -> None:
    """The user has seen the project's .mcp.json: its servers may start, until it is changed."""
    file = _project_file(project)
    if file is None or not file.is_file():
        raise ValueError("this project has no .mcp.json")
    trust.remember(file)
