"""Plugins: a folder that brings skills, MCP servers and hooks along, installed as one thing.

    ~/.minicoder/plugins/<name>/         the plugin as it came, copied by host/pluginimport.py
    ~/.minicoder/plugin-data/<name>/     what its programs want to keep, also over an update
    ~/.minicoder/plugins.json            where each came from

There is no format of our own. Three are read, which hardly differ:

    .claude-plugin/plugin.json    Claude Code: skills/, commands/, hooks/hooks.json, .mcp.json
    .codex-plugin/plugin.json     Codex: the same places
    plugin.json                   the open standard agent-plugins.org: skills/, mcp.json, hooks.json

What a plugin brings goes where the user's own things go: its skills and commands to skills.py,
as /plugin:skill, its servers to mcp.py, its hooks to hooks.py. What we have nothing for
(sub-agents, language servers, themes) is left out and named in `ignored`, so that the
settings page can say so. Nothing here runs anything.
"""

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from . import skills
from .hooks import EVENTS
from .skills import Skill

FOLDER = Path.home() / ".minicoder" / "plugins"
DATA = Path.home() / ".minicoder" / "plugin-data"
RECORDS = Path.home() / ".minicoder" / "plugins.json"
MANIFESTS = (".claude-plugin/plugin.json", ".codex-plugin/plugin.json", "plugin.json")
NAME = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
HOOK_TIMEOUT = 60  # seconds, for those that name none
# places and keys of a manifest that we have nothing for -> what the page calls it
UNKNOWN = {"agents": "agents", "lspServers": "lsp", ".lsp.json": "lsp", "output-styles": "styles", "outputStyles": "styles", "themes": "styles",
           "monitors": "monitors", "workflows": "workflows", "channels": "channels", ".app.json": "apps", "apps": "apps"}


@dataclass
class Plugin:
    name: str
    root: Path
    title: str = ""
    version: str = ""
    description: str = ""
    skills: list[Skill] = field(default_factory=list)
    servers: dict[str, dict] = field(default_factory=dict)  # as in mcp.json, ready to start
    hooks: dict[str, list[dict]] = field(default_factory=dict)  # event -> hooks, see hooks.py
    ignored: list[str] = field(default_factory=list)  # kinds of things that do nothing here
    problems: list[str] = field(default_factory=list)  # what could not be read


def manifest_of(root: Path) -> Path | None:
    return next((root / m for m in MANIFESTS if (root / m).is_file()), None)


def read(root: Path, name: str = "") -> Plugin:
    """What is in the folder. name: if its manifest has none, or there is no manifest. Raises ValueError if it is no plugin."""
    root = root.resolve()
    file = manifest_of(root)
    about = _json(file) if file is not None else {}
    portable = file is not None and file.parent == root
    title = str(about.get("name") or name or root.name)
    made = Plugin(name=re.sub(r"[^a-z0-9._-]+", "-", title.lower()).strip("-._"), root=root, title=str(about.get("displayName") or title),
                  version=str(about.get("version") or ""), description=skills._one_line(str(about.get("description") or ""), 300))
    if not NAME.match(made.name):
        raise ValueError(f"{title!r} cannot be the name of a plugin")
    _skills(made, about)
    _servers(made, about, portable)
    _hooks(made, about, portable)
    made.ignored = sorted({kind for place, kind in UNKNOWN.items() if place in about or (root / place).exists()} | set(made.ignored))
    return made


def installed() -> dict[str, Plugin]:
    """All of them, those that are off too. One that cannot be read has only its problem."""
    found = {}
    for root in sorted(FOLDER.iterdir()) if FOLDER.is_dir() else ():
        if root.is_dir() and NAME.match(root.name):
            try:
                found[root.name] = read(root, root.name)
                found[root.name].name = root.name
            except ValueError as e:
                found[root.name] = Plugin(root.name, root, title=root.name, problems=[str(e)])
    return found


def active(off=None) -> list[Plugin]:
    """Those that are on. off: names. None: what an engine has been told."""
    if off is None:
        off = {n.strip() for n in (os.getenv("MINICODER_DISABLED_PLUGINS") or "").split(",")}
    return [p for name, p in installed().items() if name not in off]


def hooks_of(plugins: list[Plugin]) -> dict[str, list[dict]]:
    return {event: [h for p in plugins for h in p.hooks.get(event, ())] for event in EVENTS}


def variables(plugin: Plugin) -> dict[str, str]:
    """What the programs of a plugin find in their environment, and ${...} in its files."""
    data = str(DATA / plugin.name)
    return {"PLUGIN_ROOT": str(plugin.root), "PLUGIN_DATA": data, "CLAUDE_PLUGIN_ROOT": str(plugin.root), "CLAUDE_PLUGIN_DATA": data}


def filled(text: str, known: dict[str, str]) -> str:
    """${NAME} and ${NAME:-otherwise}. Those that are not known stay as they are."""
    return re.sub(r"\$\{(\w+)(?::-([^}]*))?\}", lambda m: known.get(m[1], m[2] if m[2] is not None else m[0]), text)


# -- the parts -------------------------------------------------------------------------------


def _json(file: Path) -> dict:
    try:
        found = json.loads(file.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as e:
        raise ValueError(f"{file.name} cannot be read: {e}") from e
    if not isinstance(found, dict):
        raise ValueError(f"{file.name} is no JSON object")  # noqa: TRY004 -- the user reads it
    return found


def _paths(plugin: Plugin, value) -> list[Path]:
    """The files or folders that a key of the manifest names. None of them may lie outside the plugin."""
    found = []
    for one in value if isinstance(value, list) else [value]:
        if isinstance(one, str):
            path = (plugin.root / one).resolve()
            if path.is_relative_to(plugin.root) and path.exists():
                found.append(path)
            else:
                plugin.problems.append(f"{one} is not in the plugin")
    return found


def _skills(plugin: Plugin, about: dict) -> None:
    folders = [plugin.root / "skills", *_paths(plugin, about.get("skills", []))]
    files = [f for folder in folders for f in ([folder / skills.MANIFEST] if (folder / skills.MANIFEST).is_file() else sorted(folder.glob(f"*/{skills.MANIFEST}")))]
    if not files and (plugin.root / skills.MANIFEST).is_file():
        files = [plugin.root / skills.MANIFEST]
    # commands are the older form: one file each, for the user to start
    commands = about.get("commands")
    if isinstance(commands, dict):
        places = _paths(plugin, [c["source"] for c in commands.values() if isinstance(c, dict) and "source" in c])
    else:
        places = _paths(plugin, commands) if commands else [plugin.root / "commands"]
    files += [f for place in places for f in ([place] if place.is_file() else sorted(place.rglob("*.md")))]
    for file in dict.fromkeys(files):
        if not file.resolve().is_relative_to(plugin.root):
            continue
        found = skills._read_skill(file, "plugin")
        if isinstance(found, dict):
            plugin.problems.append(f"{file.relative_to(plugin.root)}: {found['reason']}")
            continue
        if file.name != skills.MANIFEST:
            found.name = file.stem.lower()
        found.name = f"{plugin.name}:{found.name}"
        if all(s.name != found.name for s in plugin.skills):
            plugin.skills.append(found)


def _parts(plugin: Plugin, about: dict, key: str, *places: str) -> list[dict]:
    """The JSON of a component: the files in their usual place, and what the manifest names or has in itself."""
    value = about.get(key, [])
    found = []
    for one in [p for p in places if (plugin.root / p).is_file()] + (value if isinstance(value, list) else [value]):
        try:
            found += [one] if isinstance(one, dict) else [_json(p) for p in _paths(plugin, one) if p.is_file()]
        except ValueError as e:
            plugin.problems.append(str(e))
    return found


def _servers(plugin: Plugin, about: dict, portable: bool) -> None:
    known = variables(plugin)
    for part in _parts(plugin, about, "mcpServers", "mcp.json" if portable else ".mcp.json"):
        servers = part.get("mcpServers", part)
        for name, spec in servers.items() if isinstance(servers, dict) else ():
            if not isinstance(spec, dict) or not (isinstance(spec.get("command"), str) or isinstance(spec.get("url"), str)):
                if not name.startswith("$"):
                    plugin.problems.append(f"{name}: a server needs a command or a url")
                continue
            # keys come from the environment of the user in Claude Code's files, the standard leaves them alone
            text = filled(json.dumps(spec), {k: json.dumps(v)[1:-1] for k, v in (known if portable else {**os.environ, **known}).items()})
            if missing := sorted(set(re.findall(r"\$\{([\w.]+)\}", text))):
                plugin.problems.append(f"{name}: needs {', '.join(missing)}, which is not set")
                continue
            made = json.loads(text)
            if "command" in made:
                if made["command"].startswith("./"):
                    made["command"] = str(plugin.root / made["command"])
                made["env"] = {**(made.get("env") or {}), **known}
                if portable:
                    made["cwd"] = str(plugin.root / made.get("cwd", ""))
            plugin.servers[re.sub(r"[^A-Za-z0-9_-]", "-", f"{plugin.name}_{name}")[:64]] = made


def _hooks(plugin: Plugin, about: dict, portable: bool) -> None:
    known = variables(plugin)
    for part in _parts(plugin, about, "hooks", "hooks.json" if portable else "hooks/hooks.json"):
        events = part.get("hooks", part)
        for event, groups in events.items() if isinstance(events, dict) else ():
            if not isinstance(groups, list):
                continue
            for group in groups:
                for hook in ([group] if portable else group.get("hooks", [])) if isinstance(group, dict) else ():
                    if event not in EVENTS or not isinstance(hook, dict) or not isinstance(hook.get("command"), str) \
                            or hook.get("type", "command") != "command" or hook.get("async") or hook.get("asyncRewake"):
                        plugin.ignored.append("hooks")  # another event, or one that is no command or runs beside the turn
                        continue
                    made = {"env": known, "timeout": hook["timeout"] if isinstance(hook.get("timeout"), (int, float)) and hook["timeout"] > 0 else HOOK_TIMEOUT}
                    if portable:
                        command = hook["command"]
                        made |= {"dialect": "portable", "cwd": str(plugin.root), "command": [
                            str(plugin.root / command) if command.startswith("./") else command, *(filled(str(a), known) for a in hook.get("args", []))]}
                    else:
                        made |= {"dialect": "claude", "matcher": group.get("matcher", ""), "command": filled(hook["command"], known),
                                 **({"if": hook["if"]} if isinstance(hook.get("if"), str) else {})}
                    plugin.hooks.setdefault(event, []).append(made)
