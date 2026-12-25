"""pocket_harness: the program itself, for the model that runs in it.

A user asks for "install this plugin" or "can you remember this?" in the conversation, not on
the settings page. Without this tool the model went through the disk and our source code for ten
minutes, or said that there is no such thing. Now it can read what there is (guide.md) and what is on,
install extensions, and switch features on.

The user agrees to each change, seeing what it brings (Permission._harness): the Host looks at the
source and says what is in it, the approval card shows that, and what is installed is the same copy.
An extension is then taken into the running conversation, see extend().
"""

import contextlib
import os
import time
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import ClassVar

from .. import export, mcp, plugins
from ..attachments import failed, stamp
from ..browser.chrome import BrowserError
from .base import Tool

GUIDE = Path(__file__).parent.parent / "guide.md"
SWITCHES = ("memory", "project_memory", "browser", "computer", "web", "skills", "background", "code_search")


class Link:
    """The way to the Host, which has the settings and does the installing."""

    def __init__(self, call: Callable[[str, dict], dict]):
        self._call = call
        self._looked: tuple | None = None  # what was asked last, and what came of it: the question and the call look at the same

    def ask(self, method: str, **arguments) -> dict:
        return self._call(method, arguments)

    def look(self, arguments: dict) -> dict:
        """What is there to install: {"look", "kind", "parts"}, or {"error"}."""
        wanted = (arguments.get("source"), tuple(arguments.get("names") or ()))
        if self._looked is None or self._looked[0] != wanted:
            try:
                found = self.ask("look", source=wanted[0], names=list(wanted[1]))
            except BrowserError as e:
                found = {"error": str(e)}
            self._looked = wanted, found
        return self._looked[1]

    def forget(self) -> None:
        self._looked = None

    def about(self, arguments: dict) -> dict:
        """For the approval: what the user agrees to. Empty if there is nothing to agree to, since nothing will happen."""
        if arguments.get("action") == "set" and problem(arguments) is None:
            return {"setting": {"name": arguments["name"], "value": arguments["value"]}}
        if arguments.get("action") == "install" and problem(arguments) is None:
            found = self.look(arguments)
            if not found.get("error") and not found.get("choose"):
                return {"extension": {"kind": found["kind"], "parts": found["parts"], "source": arguments["source"]}}
        return {}


def problem(arguments: dict) -> str | None:
    action = arguments.get("action")
    if action not in ("about", "install", "set", "export"):
        return "action is about, install, set or export"
    if action == "install" and not (isinstance(arguments.get("source"), str) and arguments["source"].strip()):
        return "install needs a source: an address on GitHub, a folder, or an MCP server"
    if action == "install" and not (isinstance(arguments.get("names", []), list) and all(isinstance(n, str) for n in arguments.get("names") or [])):
        return "names is a list of texts"
    if action == "set" and (arguments.get("name") not in SWITCHES or not isinstance(arguments.get("value"), bool)):
        return f"set needs a name ({', '.join(SWITCHES)}) and a value, true or false"
    return None


class HarnessTool(Tool):
    name = "pocket_harness"
    description = (
        "This program itself: export this conversation as a file, install plugins, skills, MCP servers; its features. Use it when the user wants the chat, its record or your thinking "
        "as a file or archive, when the user wants something installed "
        "or connected here, asks what you or this program can do, or needs a feature that is off, like memory, the browser or "
        "using desktop programs. about: a short guide, and what is on now. install: from `source`. set: switch a feature. "
        "export: this conversation with thinking, calls, results, pictures and times, as a zip file in the project; never put that together yourself. "
        "The user is asked by the program, so do not ask first, and do not look for the program's files yourself."
    )
    first_call = 'action="export" (this chat with thinking, results and times as a zip; also timezone), action="about", or action="install" with source="https://github.com/owner/repo"'
    parameters: ClassVar[dict] = {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["about", "install", "set", "export"]},
            "source": {"type": "string", "description": "install: a GitHub address, a folder, the address of an MCP server, or its JSON"},
            "names": {"type": "array", "items": {"type": "string"}, "description": "install: which ones, if there are several"},
            "name": {"type": "string", "enum": list(SWITCHES), "description": "set: the feature"},
            "value": {"type": "boolean", "description": "set: on or off"},
            "path": {"type": "string", "description": "export: the .zip file. Default: conversation-DATE.zip"},
            "timezone": {"type": "string", "description": "export: for the times, like America/New_York or -05:00. Default: that of this computer"},
        },
        "required": ["action"],
    }

    def __init__(self, link: Link, session_id: str = ""):
        self.link = link
        self._session_id = session_id
        self._agent = None  # set by Agent.__init__

    def execute(self, **arguments) -> str:
        if (wrong := problem(arguments)) is not None:
            return failed(f"Error: {wrong}")
        try:
            return getattr(self, "_" + arguments["action"])(arguments)
        except (BrowserError, OSError, ValueError) as e:
            return failed(f"Error: {e}")
        finally:
            if arguments["action"] == "install":
                self.link.forget()

    def _about(self, _arguments: dict) -> str:
        agent, state = self._agent, self.link.ask("state")
        permission = agent.permission
        lines = [f"- model: {agent.llm.model}" + (f", and {agent.executor_llm.model} carries out its plans" if agent.executor_llm is not None else ""),
                 f"- mode: {'plan' if agent.plan_mode else permission.mode if permission is not None else 'full'}",
                 *(f"- {name}: {'on' if on else 'off'}" for name, on in state["switches"].items()),
                 f"- skills: {', '.join(agent.skills.skills) if agent.skills is not None else 'none'}",
                 f"- plugins: {', '.join(state['plugins']) or 'none'}",
                 *(f"- MCP server {s['name']}: {s['status']}" + (f" ({s['error']})" if s["error"] else f", {len(s['tools'])} tools" if s["tools"] else "") for s in mcp.status())]
        return GUIDE.read_text(encoding="utf-8") + "\nWhat is on now:\n" + "\n".join(lines)

    def _set(self, arguments: dict) -> str:
        name, on = arguments["name"], arguments["value"]
        self.link.ask("set", name=name, value=on)
        return (f"{name} is {'on' if on else 'off'} now. It holds from the user's next message on, also in this conversation: finish what can be done "
                "without it, and tell the user to go on with a message if the rest needs it.")

    def _export(self, arguments: dict) -> str:
        agent, here = self._agent, Path.cwd().resolve()
        tz = export.zone(str(arguments.get("timezone") or ""))
        target = (here / Path(arguments.get("path") or f"conversation-{time.strftime('%Y%m%d-%H%M%S')}.zip").expanduser()).resolve()
        if target.suffix.lower() != ".zip" or not target.is_relative_to(here) or ".git" in target.relative_to(here).parts:
            return failed("Error: path has to be a .zip file in the working directory")
        if target.exists() and not zipfile.is_zipfile(target):
            return failed(f"Error: {target} is there already, and is something else")
        stamp(agent.messages)
        found = export.write(target, agent.messages, self._session_id, agent.llm.model, os.getcwd(), tz)
        missing = f" {found['without_time']} older ones have no time: it was not recorded then." if found["without_time"] else ""
        return (f"Written: {target}, {found['bytes']:,} bytes. conversation.md to read, conversation.json with the same as data, files/ with {found['files']} pictures and other files. "
                f"{found['messages']} messages, {found['thinking']} with thinking, {found['calls']} calls, up to this call, with the time and tokens of each step, the permission mode and the automatic reviews; from {found['from']} to {found['to']}.{missing} "
                "It is complete, so no need to check it. It has all that was said and read here, also paths and pictures of the screen: say so if it is for others.")

    def _install(self, arguments: dict) -> str:
        found = self.link.look(arguments)
        if found.get("error"):
            return failed(f"Error: {found['error']}")
        if found.get("choose"):
            return "There are several. Call it again with `names`:\n" + "\n".join(f"- {c['name']}: {c['description']}" for c in found["choose"])
        done = self.link.ask("install", look=found["look"])
        said = extend(self._agent, found["kind"], done["names"], done.get("servers") or {})
        return f"Installed: {', '.join(done['names'])}. It can be used at once, also in this conversation, and in all later ones.\n{said}".strip()


def extend(agent, kind: str, names: list[str], servers: dict[str, dict]) -> str:
    """Take what was just installed into the running conversation. The system prompt stays as it is, or the
    whole conversation would be paid for again: the result of the call says what is new."""
    lines, loader = [], agent.skills
    known = set(loader.skills) if loader is not None else set()
    entries = [{"name": n, "spec": s, "source": "user", "file": str(mcp.CONFIG_FILE)} for n, s in servers.items()]
    if kind == "plugins":
        there = plugins.installed()
        new = [there[n] for n in names if n in there]
        entries += [{"name": n, "spec": s, "source": "plugin", "file": str(p.root)} for p in new for n, s in p.servers.items()]
        if loader is not None:
            loader.plugins = [*(p for p in loader.plugins if p.name not in names), *new]
        if agent.hooks is not None:
            roots = {str(p.root) for p in new}
            for event, hooks in plugins.hooks_of(new).items():
                agent.hooks.hooks[event] = [h for h in agent.hooks.hooks[event] if h.get("env", {}).get("PLUGIN_ROOT") not in roots] + hooks
        lines += [f"{p.name}: {text}" for p in new for text in p.problems]
    if loader is not None:
        loader.scan()
        lines += [f"Skill {s.name} (load_skill): {s.description}" for n, s in loader.skills.items() if n not in known or any(n.startswith(f"{p}:") for p in names)]
    for entry in entries:
        lines.append(_connect(agent, entry))
    return "\n".join(lines)


def _connect(agent, entry: dict) -> str:
    name = entry["name"]
    if any(c.name == name for c in mcp._live_clients):
        return f"MCP server {name} runs already. If something of it has changed, that holds in the next conversation."
    client = mcp._connect(entry)
    tools = mcp._register(entry, client)
    if agent.events is not None:
        agent.events.emit("mcp_changed", servers=mcp.status())
    if not tools:
        return f"MCP server {name} does not work: {mcp._servers[name].get('error') or 'it has no tools'}"
    agent.add_mcp(tools, bool(agent.deferred))
    with contextlib.suppress(AttributeError):
        agent.mcp_servers = mcp.status()
    return f"MCP server {name}: connected. Its tools, to be loaded with tool_search: " + ", ".join(t.name for t in tools)
