"""web_search: titles, addresses and snippets from a search service."""

from typing import ClassVar

from ..websearch import Search, SearchError
from .base import Tool, quote_untrusted


class WebSearchTool(Tool):
    name = "web_search"
    description = (
        "Search the web. Returns titles, addresses and short excerpts. "
        "Excerpts can be outdated or incomplete: open the pages that matter with web_fetch."
    )
    parameters: ClassVar[dict] = {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": "What to search for. Never put secrets or private data in it.",
            },
            "count": {
                "type": "integer",
                "description": "Number of results (default 6, max 20)",
            },
        },
        "required": ["query"],
    }

    def __init__(self, search: Search):
        self._search = search

    def execute(self, query: str, count: int = 6) -> str:
        if not query.strip():
            return "Error: query is empty"
        try:
            hits = self._search(query, max(1, min(int(count), 20)))
        except SearchError as e:
            return f"Error: {e}"
        if not hits:
            return "No results."
        lines = [f"{i}. {h.title}\n   {h.url}\n   {' '.join(h.snippet.split())[:500]}" for i, h in enumerate(hits, 1)]
        return quote_untrusted("\n".join(lines), "search results", query)
