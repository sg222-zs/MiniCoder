"""What the model wants to install for the user: one source, whatever it is. See tools/harness.py.

look finds out what there is and keeps it, install takes that same copy: what the user has agreed to.
The parts look alike for all kinds, as pluginimport.describe() has them, so that the approval shows
them alike: the commands that would run on this computer, the servers, the skills in full.
"""

import json
import re
import secrets
from pathlib import Path
from urllib.parse import urlsplit

from .. import mcp
from . import mcp_config
from .pluginimport import PluginImport
from .skillimport import GITHUB, Import

SHORT = re.compile(r"[\w.-]+/[\w.-]+")  # owner/repo


class Extensions:
    """Of one conversation. The last look counts."""

    def __init__(self):
        self.forget()

    def forget(self) -> None:
        if getattr(self, "_import", None) is not None:
            self._import.forget()
        self._import: Import | None = None
        self._servers: dict[str, dict] = {}
        self._look, self._kind, self._names = "", "", []

    def look(self, source, names: list[str], cwd: str) -> dict:
        """{"look", "kind": plugins, skills or servers, "parts"}, or {"choose": [{"name", "description"}]} if there
        are several and none is named. Raises ValueError, OSError."""
        if not isinstance(source, str) or not source.strip():
            raise ValueError("a source is needed")
        self.forget()
        source = source.strip()
        folder = Path(cwd, source).expanduser()
        if source.startswith("{"):
            return self._look_at_servers(_named(source, names))
        if not GITHUB.fullmatch(source) and re.match(r"https?://", source):
            return self._look_at_servers(mcp_config.parse(json.dumps({(names or [_name_of(source)])[0]: {"url": source}})))
        online = not folder.is_dir()
        if online and SHORT.fullmatch(source):
            source = f"https://github.com/{source}"
        kinds = (("plugins", PluginImport), ("skills", Import))
        for kind, importer in kinds:
            made = importer()
            try:
                found = made.look_on_github(source) if online else made.look_in_folder(str(folder))
            except ValueError as e:
                made.forget()
                if kind == "plugins" and "there is no plugin in it" in str(e):
                    continue  # it may have skills that are no plugin
                raise
            break
        self._import, self._kind, self._look = made, kind, found["look"]
        parts = [p if kind == "plugins" else _as_part(p) for p in found[kind]]
        there = {p["name"]: p for p in parts}
        chosen = [n for n in dict.fromkeys(names) if n in there] if names else list(there)
        if names and len(chosen) < len(set(names)):
            raise ValueError(f"there is no {', '.join(sorted(set(names) - set(chosen)))} in it, only {', '.join(there) or 'nothing we can use'}")
        elsewhere = found.get("elsewhere") or []
        if not chosen and not elsewhere:
            raise ValueError("there is nothing in it that works here: " + "; ".join(f"{s['path']}: {s['reason']}" for s in found["skipped"])[:600])
        if len(chosen) != 1 and not names:
            return {"choose": [*({"name": p["name"], "description": p["description"][:200]} for p in parts),
                               *({"name": e["name"], "description": f"{e['description'][:200]} (source: {e['address']})"} for e in elsewhere)][:80]}
        self._names = chosen
        return {"look": self._look, "kind": kind, "parts": [there[n] for n in chosen]}

    def _look_at_servers(self, servers: dict[str, dict]) -> dict:
        self._servers, self._kind, self._look, self._names = servers, "servers", secrets.token_hex(8), list(servers)
        runs = lambda s: s.get("url") or " ".join([s["command"], *s.get("args", [])])
        return {"look": self._look, "kind": "servers", "parts": [_part(name, servers=[{"name": name, "runs": runs(spec), "remote": "url" in spec}])
                                                                 for name, spec in servers.items()]}

    def install(self, look) -> dict:
        """{"kind", "names", "servers"}"""
        if not self._look or look != self._look:
            raise ValueError("this look is over: ask for it again")
        kind, names, servers = self._kind, self._names, self._servers
        if kind == "servers":
            mcp_config.add(servers)
        else:
            names = self._import.install(look, names)
        self.forget()
        return {"kind": kind, "names": names, "servers": servers}


def _named(text: str, names: list[str]) -> dict[str, dict]:
    """The JSON of servers, or of one without a name, as documentation often has it."""
    try:
        data = json.loads(text)
    except ValueError as e:
        raise ValueError(f"this is not JSON: {e}") from e
    if isinstance(data, dict) and ("command" in data or "url" in data):
        name = names[0] if names else _name_of(data["url"]) if "url" in data else re.sub(r"[^\w-]+", "-", str((data.get("args") or [data["command"]])[-1])).strip("-")[:40]
        text = json.dumps({name or "server": data})
    return mcp_config.parse(text)


def _name_of(url: str) -> str:
    """https://mcp.context7.com/mcp is context7."""
    parts = [p for p in (urlsplit(url).hostname or "").split(".")[:-1] if p not in ("www", "mcp", "api")]
    name = re.sub(r"[^\w-]+", "-", parts[-1] if parts else "server")
    taken = mcp.read_config(mcp.CONFIG_FILE)
    return name if name not in taken or taken[name].get("url") == url else f"{name}-2"


def _part(name: str, description: str = "", skills=(), servers=()) -> dict:
    return {"name": name, "title": name, "version": "", "description": description, "skills": list(skills), "servers": list(servers),
            "hooks": [], "ignored": [], "problems": []}


def _as_part(skill: dict) -> dict:
    return _part(skill["name"], skill["description"], [{"name": skill["name"], "description": skill["description"], "text": skill["text"]}])
