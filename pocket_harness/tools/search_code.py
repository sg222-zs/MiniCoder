"""search_code: ranked code locations for a natural-language or identifier query."""

import os
from typing import ClassVar

from ..repomap import RepoIndex, format_hits
from .base import Tool


class SearchCodeTool(Tool):
    name = "search_code"
    description = (
        "Search the repository by meaning: give words or identifiers (in English, "
        "e.g. 'retry failed request' or 'parse_config') and get the most "
        "relevant functions, classes and code windows, ranked, with file:line ranges "
        "and a short preview. Use this first when you don't know where something is "
        "implemented; use grep when you already know the exact string. "
        "Results reflect the current files, including your own edits."
    )
    parameters: ClassVar[dict] = {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": "Words or identifiers describing the code you are looking for",
            },
            "top_k": {
                "type": "integer",
                "description": "How many results to return (default 10, max 30)",
            },
        },
        "required": ["query"],
    }

    def __init__(self, index: RepoIndex | None = None):
        # one index per session, shared with the repo map and (via copy.copy)
        # with sub-agents; built lazily if none is handed in
        self.index = index

    def execute(self, query: str, top_k: int = 10) -> str:
        if not query or not query.strip():
            return "Error: query is empty"
        if self.index is None:
            self.index = RepoIndex(os.getcwd())
        top_k = max(1, min(int(top_k), 30))
        hits = self.index.search(query, top_k=top_k)
        result = format_hits(hits, query)
        if self.index.truncated:
            result += f"\n(note: only the first {self.index.max_files} files are indexed)"
        return result
