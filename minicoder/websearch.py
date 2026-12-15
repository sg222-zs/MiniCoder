"""Search services for the web_search tool.

A service is a function (query, count) -> list[Hit]. To add one, write that
function and give it a name in make_search(). Two are built in: Tavily, a
hosted API made for agents, and SearXNG, which you run yourself.
"""

import json
import os
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urlencode

TIMEOUT = 20
MAX_REPLY = 5_000_000


@dataclass
class Hit:
    title: str
    url: str
    snippet: str


Search = Callable[[str, int], list[Hit]]


class SearchError(Exception):
    """Text for the model: why there are no results."""


def make_search(name: str, searxng_url: str | None = None) -> Search | None:
    """The configured service. None if there is none; ValueError if its settings are incomplete."""
    if name == "tavily":
        key = (os.getenv("TAVILY_API_KEY") or "").strip()
        if not key:
            raise ValueError("MINICODER_SEARCH=tavily needs TAVILY_API_KEY")
        return lambda query, count: tavily(query, count, key)
    if name == "searxng":
        if not searxng_url:
            raise ValueError("MINICODER_SEARCH=searxng needs MINICODER_SEARXNG_URL, e.g. http://localhost:8888")
        return lambda query, count: searxng(query, count, searxng_url)
    return None


def tavily(query: str, count: int, key: str, url: str = "https://api.tavily.com/search") -> list[Hit]:
    return _hits(_request(urllib.request.Request(
        url, data=json.dumps({"query": query, "max_results": count}).encode(),
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
    )), count)


def searxng(query: str, count: int, base: str) -> list[Hit]:
    """The instance must list json under search.formats in its settings.yml, or it answers 403."""
    return _hits(_request(urllib.request.Request(
        f"{base.rstrip('/')}/search?{urlencode({'q': query, 'format': 'json'})}", headers={"Accept": "application/json"},
    )), count)


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None  # urllib would send the key along to wherever it leads


def _request(request) -> dict:
    try:
        with urllib.request.build_opener(_NoRedirects).open(request, timeout=TIMEOUT) as response:
            return json.loads(response.read(MAX_REPLY))
    except urllib.error.HTTPError as e:
        raise SearchError(f"the search service answered HTTP {e.code}") from None
    except (OSError, ValueError) as e:
        raise SearchError(f"the search service could not be used: {e}") from None


def _hits(reply, count: int) -> list[Hit]:
    """Both services name these fields alike."""
    results = reply.get("results") if isinstance(reply, dict) else None
    if not isinstance(results, list):
        raise SearchError("the search service sent an unexpected reply")
    return [
        Hit(str(r.get("title") or r["url"]), str(r["url"]), str(r.get("content") or ""))
        for r in results if isinstance(r, dict) and r.get("url")
    ][:count]
