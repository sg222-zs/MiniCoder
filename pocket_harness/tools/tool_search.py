"""tool_search: tools whose descriptions are sent only once the model asks for them (U6e).

Every request carries the description of every tool, and an MCP server often brings dozens.
So some tools are deferred: the system prompt names them in one line each, and their full
description joins the requests after the model has found them here. This is what Claude Code,
Codex and Copilot do; it needs nothing of the model or the service.

Loading changes the list of tools, so that one request misses the cache; later ones hit it
again. A tool that is loaded stays loaded for the rest of the conversation.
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


def loaded_in(text: str) -> list[str]:
    """The names a result of this tool says it has loaded: to load them again in a resumed conversation."""
    found = LOADED.match(text or "")
    return [n.strip() for n in found[1].split(",")] if found else []


class ToolSearchTool(Tool):
    name = "tool_search"
    description = (
        "Load tools listed under '# Tools to load', so that you can call them. Give their exact names as "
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

    def execute(self, query: str) -> str:
        agent = self._agent
        query = (query or "").strip()
        agent.wait_mcp(query)
        candidates = {name: agent._tool_by_name[name] for name in agent.deferred if name in agent._tool_by_name}
        for name, tool in agent._tool_by_name.copy().items():
            if name.startswith("mcp__") and name.split("__", 2)[1] in agent.mcp_pending:
                candidates[name] = tool
        if query.lower().startswith("select:"):
            wanted = [n.strip() for n in query[7:].split(",") if n.strip()]
            found = [n for n in wanted if n in candidates]
            unknown = [n for n in wanted if n not in candidates]
        else:
            terms = [t for t in re.split(r"[\s,]+", query.lower()) if t]
            scored = []
            for name, tool in candidates.items():
                text = (tool.description or "").lower()
                score = sum(3 * (term in name.lower()) + (term in text) for term in terms)
                if score:
                    scored.append((-score, name))
            found, unknown = [name for _, name in sorted(scored)[:MAX_RESULTS]], []
        if not found:
            pending = [name for name, done in agent.mcp_pending.items() if not done.is_set()]
            if pending:
                return "No match yet. To wait for one connecting MCP server, search its name: " + ", ".join(pending)
            names = ", ".join(sorted(candidates)) or "none"
            return f"Error: no tool matches {query!r}" + (f" (unknown: {', '.join(unknown)})" if unknown else "") + f". Tools to load: {names}"
        agent.load(found)
        parts = [f"Loaded: {', '.join(found)}. They can be called from now on."]
        if unknown:
            parts.append(f"Not found: {', '.join(unknown)}.")
        for name in found:
            tool = candidates[name]
            parts.append(f"## {name}\n{tool.description}\nParameters: {json.dumps(tool.parameters, ensure_ascii=False)}")
        return "\n\n".join(parts)
