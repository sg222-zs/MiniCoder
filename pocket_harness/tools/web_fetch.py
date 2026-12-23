"""web_fetch: the text of one web page."""

from dataclasses import replace
from typing import ClassVar

from ..webpage import FetchError, fetch, page_text
from .base import Tool, quote_untrusted

MAX_CHARS = 20_000
KEPT = 4  # pages of which a part is still unread


class WebFetchTool(Tool):
    name = "web_fetch"
    description = (
        "Fetch a public web page (http or https) and return its text, with headings and links. "
        "Cannot run JavaScript, log in, or reach local addresses."
    )
    parameters: ClassVar[dict] = {
        "type": "object",
        "properties": {
            "url": {
                "type": "string",
                "description": "Full address of the page",
            },
            "offset": {
                "type": "integer",
                "description": "Character to start from, to continue a long page. Default 0.",
            },
        },
        "required": ["url"],
    }

    def __init__(self, allow_private: bool = False):
        self._allow_private = allow_private  # for tests with a local server
        self._pages: dict[str, tuple] = {}  # address -> what was read of it, for whoever reads on

    def execute(self, url: str, offset: int = 0) -> str:
        offset = max(0, offset)
        page, title, text = self._pages.get(url, (None, "", "")) if offset else (None, "", "")
        try:
            if page is None:
                page = fetch(url, allow_private=self._allow_private)
                if page.redirect:
                    return (
                        f"{url} redirects to another site, which was not opened:\n{page.redirect}\n"
                        "Call web_fetch with that address if you need it."
                    )
                title, text = page_text(page)
        except FetchError as e:
            return f"Error: {e}"
        # the same version for all its parts, and without loading it again for each
        self._pages.pop(url, None)
        if offset + MAX_CHARS < len(text):
            self._pages = dict([*self._pages.items(), (url, (replace(page, body=b""), title, text))][-KEPT:])
        part = text[offset:offset + MAX_CHARS]
        notes = []
        if not text:
            notes.append("The page contains no text; it may need JavaScript.")
        elif not part:
            notes.append(f"Nothing at offset {offset}: the text has {len(text)} characters.")
        if offset + len(part) < len(text):
            notes.append(f"{len(text)} characters in total; continue with offset={offset + len(part)}.")
        elif page.truncated:
            notes.append("The page was too large to download in full; the end is missing.")
        heading = f"# {title}\n\n" if title and offset == 0 else ""
        return "\n".join([quote_untrusted(heading + part, "web page", page.url), *notes])
