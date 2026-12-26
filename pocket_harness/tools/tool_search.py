"""tool_search: tools whose descriptions are sent only once the model asks for them (U6e).

Every request carries the description of every tool, and an MCP server often brings dozens.
So some tools are deferred: the requests have a placeholder for each, its name and one line,
and the result of a search here has the full description. This is what Claude Code does; it
needs nothing of the model or the service.

The list of tools stands at the very beginning of a request. If it changed when a tool is
loaded, the service would find nothing of the conversation in its cache. So the placeholders
are there from the first request on and stay, see Agent._tool_schemas for the exceptions.
"""

import json
import re
from typing import ClassVar

from .base import Tool

MAX_RESULTS = 5
LOADED = re.compile(r"\ALoaded: ([^\n.]+)\.", re.MULTILINE)


def summary(tool: Tool, limit: int = 80) -> str:
    """The first sentence of its description, for the list in the system prompt."""
    text = " ".join((tool.description or "").split())
    first = re.split(r"(?<=[.!?。])\s", text, maxsplit=1)[0]
    return first if len(first) <= limit else first[: limit - 3].rstrip() + "..."


def placeholder(tool: Tool) -> dict:
    """What stands for a deferred tool in the requests, before and after it is loaded."""
    how = f"Call it at once, there is no need to load it: {tool.first_call}. The result tells the rest" if tool.first_call else "Load first"
    return {"type": "function", "function": {
        "name": tool.name, "description": f"{summary(tool)} ({how}.)",
        "parameters": {"type": "object", "properties": {}, "additionalProperties": True}}}


def heading(name: str) -> str:
    return f"## {name}\n"


def described(tool: Tool) -> str:
    return f"{heading(tool.name)}{tool.description}\nParameters: {json.dumps(tool.parameters, ensure_ascii=False)}"


def loaded_in(text: str) -> list[str]:
    """The names a result of this tool says it has loaded: to load them again in a resumed conversation."""
    found = LOADED.match(text or "")
    return [n.strip() for n in found[1].split(",")] if found else []


class ToolSearchTool(Tool):
    name = "tool_search"
    description = (
        "Load tools that say 'Load first', so that you can call them. Give their exact names as "
        "'select:name1,name2', or keywords to search names and descriptions. Returns their descriptions and "
        "parameters; from then on they can be called like any other tool."
    )
    parameters: ClassVar[dict] = {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "'select:name1,name2', or keywords"},
        },
        "required": ["query"],
    }

    def __init__(self, agent):
        self._agent = agent
        if agent.mcp_pending:
            # not as the last line of the system prompt: there a model took it for news, and thought about it in 65 of 147 steps
            self.description = (f"{type(self).description} MCP servers with more tools: {', '.join(agent.mcp_pending)}. "
                                "For those of one, search for its name; that waits until it is connected.")

    def execute(self, query: str) -> str:
        agent = self._agent
        query = (query or "").strip()
        agent.wait_mcp(query)
        candidates = {name: agent._tool_by_name[name] for name in agent.deferred if name in agent._tool_by_name}
        for name, tool in agent._tool_by_name.copy().items():
            if name.startswith("mcp__") and name.split("__", 2)[1] in agent.mcp_pending:
                candidates[name] = tool
        # those that need no loading. A model that looks for one gets told so, or it would go on looking
        ready = {name: tool for name, tool in agent._tool_by_name.copy().items() if name not in candidates and name != self.name}
        if query.lower().startswith("select:"):
            wanted = [n.strip() for n in query[7:].split(",") if n.strip()]
            found = [n for n in wanted if n in candidates]
            unknown = [n for n in wanted if n not in candidates]
            have = [n for n in unknown if n in ready]
            unknown = [n for n in unknown if n not in ready]
        else:
            terms = [t for t in re.split(r"[\s,]+", query.lower()) if t]
            scored = []
            for name, tool in candidates.items():
                text = (tool.description or "").lower()
                score = sum(3 * (term in name.lower()) + (term in text) for term in terms)
                if score:
                    scored.append((-score, name))
            found, unknown = [name for _, name in sorted(scored)[:MAX_RESULTS]], []
            have = [] if found else [name for name in ready if any(len(term) > 2 and term in name.lower() for term in terms)]
        at_once = f"Needs no loading, call it directly: {', '.join(have)}." if have else ""
        if not found and have and not unknown:
            return at_once
        if not found:
            pending = [name for name, done in agent.mcp_pending.items() if not done.is_set()]
            if pending:
                return "No match yet. To wait for one connecting MCP server, search its name: " + ", ".join(pending)
            names = ", ".join(sorted(candidates)) or "none"
            if have:
                return f"{at_once} Not found: {', '.join(unknown)}. Tools to load: {names}"
            return f"Error: no tool matches {query!r}" + (f" (unknown: {', '.join(unknown)})" if unknown else "") + f". Tools to load: {names}"
        known = [n for n in found if n in agent.loaded and n not in agent.not_described([n])]
        agent.load(found)
        parts = [f"Loaded: {', '.join(found)}. They can be called from now on."]
        if at_once:
            parts.append(at_once)
        if unknown:
            parts.append(f"Not found: {', '.join(unknown)}.")
        if known:
            parts.append(f"Described above already: {', '.join(known)}.")
        return "\n\n".join([*parts, *(described(candidates[name]) for name in found if name not in known)])
