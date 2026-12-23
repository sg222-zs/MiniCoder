"""Fetch a page and reduce it to its text, for the web_fetch tool.

The address comes from a model that may have been talked into it by the last
page it read, so fetching is the careful part:

- http and https only, and only to public addresses. Otherwise a page could
  make the agent read the router's admin page or a database on localhost.
- The check and the connection use the same DNS answer: we look the name up
  once and connect to that address. Looking it up twice would let a hostile
  name server say "public" first and "127.0.0.1" second (DNS rebinding).
- A redirect is checked like a new address. One that leads to another host is
  not followed but reported: consent was given for this host, and the next
  web_fetch call asks for the other one.
- No cookies, no credentials, GET only; time and size are limited.

Extraction uses the standard library's HTML parser. It keeps headings, lists,
tables, code and links, and drops what the page does not show: a favourite
place to hide instructions for an agent.
"""

import codecs
import contextlib
import http.client
import ipaddress
import re
import socket
import ssl
import threading
import time
import zlib
from dataclasses import dataclass
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit
from xml.etree import ElementTree

from . import __version__
from .outputs import tight

MAX_BYTES = 3_000_000
MAX_REDIRECTS = 5
MAX_ABOUT = 300  # characters of the description of an entry of a feed
STEP_TIMEOUT = 10  # seconds for one connect or read
DEADLINE = 30  # seconds for one request; a server that drips bytes resets the other limit
USER_AGENT = f"Mozilla/5.0 (compatible; PocketHarness/{__version__})"

# Proxies such as Clash answer DNS queries with placeholders from this range
# (reserved for benchmarks, so no real host has one) and connect by name. They
# then also decide where a name leads: our check cannot see through them.
FAKE_IP = ipaddress.ip_network("198.18.0.0/15")
NAT64 = ipaddress.ip_network("64:ff9b::/96")


class FetchError(Exception):
    """Text for the model: why there is no page."""


class _Dropped(FetchError):
    """The server hung up without an answer. Often it answers the next time."""


@dataclass
class Page:
    url: str  # after redirects on the same host
    content_type: str = ""
    charset: str | None = None
    body: bytes = b""
    truncated: bool = False
    redirect: str | None = None  # to another host, not followed


# -- addresses ---------------------------------------------------------------------------


def split_url(url):
    """The parts of an address we are willing to open. Raises FetchError."""
    if not isinstance(url, str) or re.search(r"[\s\\\x00-\x1f\x7f]", url.strip()):
        raise FetchError("not a valid URL")
    try:
        parts = urlsplit(url.strip())
        host, _ = parts.hostname, parts.port
        if host and not host.isascii():
            host.encode("idna")
    except ValueError as e:
        raise FetchError(f"not a valid URL: {e}") from None
    if parts.scheme not in ("http", "https"):
        raise FetchError("only http:// and https:// addresses are supported")
    if not host or parts.username is not None or parts.password is not None:
        raise FetchError("the URL needs a host and must not contain a user name")
    return parts


def host_of(url) -> str | None:
    """The host a URL leads to, as permission rules spell it. None if web_fetch would reject the URL."""
    try:
        return _host(split_url(url))
    except FetchError:
        return None


def is_local(host: str | None) -> bool:
    """This computer, where the user's own projects run."""
    return host is not None and (host in ("localhost", "127.0.0.1", "::1") or host.endswith(".localhost"))


def _host(parts) -> str:
    host = parts.hostname.rstrip(".").lower()
    return host if host.isascii() else host.encode("idna").decode("ascii")


def is_public(address: str) -> bool:
    ip = ipaddress.ip_address(address.partition("%")[0])
    if ip.version == 6:
        if ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped
        elif ip in NAT64:  # an IPv4 address in disguise as well
            ip = ipaddress.ip_address(int(ip) & 0xFFFFFFFF)
    return ip.is_global and not ip.is_multicast


def _look_up(host: str, port: int, allow_private: bool) -> list[str]:
    """Addresses that may be connected to. One private address among them is enough to refuse."""
    try:
        addresses = list(dict.fromkeys(info[4][0] for info in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)))
    except (OSError, UnicodeError) as e:
        raise FetchError(f"cannot find the host {host}: {e}") from None
    if allow_private:
        return addresses
    for address in addresses:
        fake = address != host and ipaddress.ip_address(address.partition("%")[0]) in FAKE_IP
        if not (fake or is_public(address)):
            raise FetchError(f"{host} is not a public address ({address}); local and private networks are off limits")
    return addresses


# -- fetching ------------------------------------------------------------------------------


def fetch(url: str, allow_private: bool = False) -> Page:
    """GET a page. Raises FetchError. allow_private is for tests."""
    origin = _host(split_url(url))
    url = url.strip()
    for _ in range(MAX_REDIRECTS + 1):
        parts = split_url(url)
        if _host(parts) != origin:
            return Page(url=url, redirect=url)
        try:
            result = _get(url, parts, allow_private)
        except _Dropped:  # some servers hang up now and then, during TLS or before the answer
            time.sleep(1)
            result = _get(url, parts, allow_private)
        if isinstance(result, Page):
            return result
        url = urljoin(url, result)
    raise FetchError(f"more than {MAX_REDIRECTS} redirects")


def _get(url: str, parts, allow_private: bool) -> Page | str:
    """One request: the page, or where it redirects to."""
    host, secure = _host(parts), parts.scheme == "https"
    port = parts.port or (443 if secure else 80)
    addresses = _look_up(host, port, allow_private)
    target = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    target = re.sub(r"[^\x21-\x7e]", lambda m: "".join(f"%{b:02X}" for b in m.group().encode("utf-8", "replace")), target)
    sock = _connect(addresses, port)
    raw = sock.dup()  # TLS takes over the original
    expired = threading.Event()

    def hang_up():
        expired.set()
        with contextlib.suppress(OSError):
            raw.shutdown(socket.SHUT_RDWR)  # wakes a read that is waiting

    timer = threading.Timer(DEADLINE, hang_up)
    timer.daemon = True
    timer.start()
    try:
        if secure:
            sock = ssl.create_default_context().wrap_socket(sock, server_hostname=host)
        connection = http.client.HTTPConnection(host, port)
        connection.sock = sock  # already connected, to the address we checked
        name = f"[{host}]" if ":" in host else host
        connection.request("GET", target, headers={
            "Host": name if parts.port is None else f"{name}:{port}", "User-Agent": USER_AGENT,
            "Accept": "text/html,text/plain,*/*;q=0.5", "Accept-Encoding": "gzip", "Connection": "close",
        })
        response = connection.getresponse()
        location = response.getheader("Location")
        if response.status in (301, 302, 303, 307, 308) and location:
            # servers send non-ASCII addresses as raw UTF-8, which http.client reads as Latin-1
            with contextlib.suppress(UnicodeError):
                location = location.encode("latin-1").decode("utf-8")
            return location.strip()
        if response.status != 200:
            raise FetchError(f"HTTP {response.status} {response.reason}")
        body, truncated = _read_body(response)
        if expired.is_set():  # the cut may look like a normal end
            raise TimeoutError
        return Page(url, response.headers.get_content_type(), response.headers.get_content_charset(), body, truncated)
    except (OSError, http.client.HTTPException, zlib.error) as e:
        reason = f"took longer than {DEADLINE} seconds" if expired.is_set() else f"{type(e).__name__}: {e}"
        dropped = not expired.is_set() and isinstance(e, (ssl.SSLEOFError, ConnectionResetError, http.client.RemoteDisconnected))
        raise (_Dropped if dropped else FetchError)(f"request to {host} failed: {reason}") from None
    finally:
        timer.cancel()
        sock.close()
        raw.close()


def _connect(addresses: list[str], port: int) -> socket.socket:
    problem: Exception | None = None
    for address in addresses[:3]:
        try:
            return socket.create_connection((address, port), timeout=STEP_TIMEOUT)
        except OSError as e:
            problem = e
    raise FetchError(f"cannot connect: {problem}")


def _read_body(response) -> tuple[bytes, bool]:
    encoding = (response.getheader("Content-Encoding") or "identity").strip().lower()
    if encoding not in ("identity", "gzip"):
        raise FetchError(f"unsupported content encoding {encoding}")
    unzip = zlib.decompressobj(16 + zlib.MAX_WBITS) if encoding == "gzip" else None
    body = bytearray()
    while len(body) <= MAX_BYTES:
        chunk = response.read(65536)
        if not chunk:
            return bytes(body), False
        # limited while unpacking: a few kilobytes of gzip can hold gigabytes
        body += unzip.decompress(chunk, MAX_BYTES + 1 - len(body)) if unzip else chunk
    return bytes(body[:MAX_BYTES]), True


# -- text ------------------------------------------------------------------------------------


def page_text(page: Page) -> tuple[str, str]:
    """(title, text) of a page. Raises FetchError if it is not text."""
    kind = page.content_type
    html = kind in ("text/html", "application/xhtml+xml")
    if not html and not (kind.startswith("text/") or re.search(r"[/+](json|xml|javascript|yaml|toml)$", kind)):
        raise FetchError(f"the address returns {kind}, not text")
    text = _decode(page, html)
    if html:
        return extract(text, page.url)
    if kind.endswith("json"):
        return "", tight(text)
    return (feed(text) if "xml" in kind or text.lstrip()[:5] == "<?xml" else None) or ("", text)


def feed(xml: str) -> tuple[str, str] | None:
    """Title and entries of an RSS or Atom feed, or None if it is none. As it comes, more than half of it is
    markup, and the description often says the headline again."""
    if "<!ENTITY" in xml or not re.search(r"<(rss|feed|rdf:RDF)[\s>]", xml[:2000]):
        return None  # entities can blow up, and no feed needs its own
    try:
        root = ElementTree.fromstring(xml.strip())
    except ElementTree.ParseError:
        return None  # cut off or broken: as it is

    def name(e) -> str:
        return e.tag.rpartition("}")[2] if isinstance(e.tag, str) else ""

    def said(e, *names: str) -> str:
        for wanted in names:
            for child in e:
                if name(child) == wanted and (text := "".join(child.itertext()).strip()):
                    return " ".join((extract(text)[1] if "<" in text or "&" in text else text).split())
        return ""

    def link(e) -> str:
        links = [c for c in e if name(c) == "link"]
        found = next((c for c in links if c.get("rel", "alternate") == "alternate"), None)
        return ((found.text or "").strip() or found.get("href", "")) if found is not None else ""

    entries = []
    for e in root.iter():
        if name(e) not in ("item", "entry"):
            continue
        title, about = said(e, "title"), said(e, "description", "summary", "content")
        facts = " · ".join(filter(None, [said(e, "pubDate", "published", "updated", "date"), said(e, "source")]))
        plain = re.sub(r"\]\([^)]*\)|\[", "", about)
        if title and plain.startswith(title):
            about = ""
        about = about if len(about) <= MAX_ABOUT else about[:MAX_ABOUT].rstrip() + "..."
        head = f"[{title or 'untitled'}]({link(e)})" if link(e) else title
        entries.append(f"- {head}" + (f" · {facts}" if facts else "") + (f"\n  {about}" if about else ""))
    channel = next((c for c in root if name(c) == "channel"), root)
    return (said(channel, "title"), "\n".join(entries)) if entries else None


def _decode(page: Page, html: bool) -> str:
    charset = page.charset
    if charset is None and html:
        declared = re.search(rb"<meta[^>]+charset\s*=\s*[\"']?\s*([\w-]+)", page.body[:4096], re.IGNORECASE)
        charset = declared.group(1).decode("ascii") if declared else None
    charset = (charset or "utf-8").lower()
    if charset in ("gb2312", "gbk"):
        charset = "gb18030"  # its superset: pages often use characters they did not declare
    try:
        codecs.lookup(charset)
    except LookupError:
        charset = "utf-8"
    return page.body.decode(charset, errors="replace")


def extract(html: str, base_url: str = "") -> tuple[str, str]:
    """Title and readable text of an HTML document."""
    reader = _Reader(base_url)
    reader.feed(html)
    reader.close()
    # the main part if the page marks it and it is not just a shell
    for name in ("main", "article"):
        text = _tidy("\n\n".join("".join(reader.out[a:b]) for a, b in reader.ranges[name]))
        if len(text) >= 200:
            break
    else:
        text = _tidy("".join(reader.out))
    return " ".join(reader.title.split()), text


def _tidy(text: str) -> str:
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"(?m)^ *[-|][-| ]*$\n?", "", text)  # empty list items and table rows
    return re.sub(r"\n{3,}", "\n\n", text).strip()


_VOID = frozenset([
    "area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr",
])
_DROPPED = frozenset([
    "script", "style", "noscript", "template", "svg", "iframe", "object", "canvas", "select", "button", "textarea",
    "nav", "footer", "aside", "dialog",
])
_BLOCKS = frozenset([
    "address", "article", "aside", "blockquote", "details", "div", "dl", "fieldset", "figure", "footer", "form",
    "h1", "h2", "h3", "h4", "h5", "h6", "header", "main", "nav", "ol", "p", "pre", "section", "table", "ul",
])
# an opening tag that ends an open one of these, since authors may leave out the end tag
_ENDS = {**{tag: {"p"} for tag in _BLOCKS}, "li": {"p", "li"}, "dt": {"p", "dt", "dd"}, "dd": {"p", "dt", "dd"},
         "td": {"p", "td", "th"}, "th": {"p", "td", "th"}, "tr": {"p", "td", "th", "tr"}}
_MAX_DEPTH = 500  # deeper nesting is an attack on the parser, not a page
_INVISIBLE = re.compile(r"display\s*:\s*none|visibility\s*:\s*hidden|(font-size|opacity)\s*:\s*0*\.?0+(?![\d.])", re.IGNORECASE)


class _Reader(HTMLParser):
    def __init__(self, base_url: str):
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self.title = ""
        self.out: list[str] = []
        self._open: list[tuple[str, bool, str]] = []  # (tag, is it or a parent dropped?, region it starts)
        self.ranges: dict[str, list[list]] = {"main": [], "article": []}  # [start, end or None] in out
        self._link: tuple[int, str] | None = None  # (start in out, address)

    @property
    def _dropping(self) -> bool:
        return bool(self._open) and self._open[-1][1]

    def _inside(self, tag: str) -> bool:
        return any(entry[0] == tag for entry in self._open)

    def _new_line(self, count: int = 1) -> None:
        self.out.append("\n" * count)

    def handle_starttag(self, tag, attrs):
        while self._open and self._open[-1][0] in _ENDS.get(tag, ()):
            self._pop()
        attributes = dict(attrs)
        hidden = (
            "hidden" in attributes or attributes.get("aria-hidden") == "true"
            or _INVISIBLE.search(attributes.get("style") or "") is not None
        )
        role = attributes.get("role")
        dropped = self._dropping or tag in _DROPPED or hidden or role in ("navigation", "search")
        region = "main" if role == "main" else tag if tag in self.ranges else ""
        if region and (dropped or self._in_region(region)):
            region = ""
        if tag not in _VOID and len(self._open) < _MAX_DEPTH:
            self._open.append((tag, dropped, region))
        else:
            region = ""  # nothing would end it
        if dropped:
            return
        if tag == "br":
            self._new_line()
        elif tag == "hr":
            self._new_line(2)
        elif re.fullmatch(r"h[1-6]", tag):
            self.out += ["\n\n", "#" * int(tag[1]) + " "]
        elif tag == "li":
            self.out += ["\n", "- "]
        elif tag in ("tr", "dt", "dd"):
            self._new_line()
        elif tag in ("td", "th"):
            self.out.append("| ")
        elif tag == "pre":
            self.out.append("\n\n```\n")
        elif tag in _BLOCKS:
            # a paragraph that opens a list item or a cell stays on its line
            if not (self.out and self.out[-1] in ("- ", "| ")):
                self._new_line(2 if tag in ("p", "table", "ul", "ol", "dl", "blockquote") else 1)
        elif tag == "a" and self._link is None:
            address = urljoin_safe(self.base_url, attributes.get("href") or "")
            if address.startswith(("http://", "https://")) and not (attributes.get("href") or "").startswith("#"):
                if self.out and self.out[-1].endswith(")"):
                    self.out.append(" ")  # menus put links side by side
                self._link = (len(self.out), address)
        if region:
            self.ranges[region].append([len(self.out), None])

    def _in_region(self, region: str) -> bool:
        return any(entry[2] == region for entry in self._open)

    def handle_endtag(self, tag):
        if self._inside(tag):
            while self._pop() != tag:
                pass

    def _pop(self) -> str:
        tag, dropped, region = self._open.pop()
        if not dropped:
            if tag == "pre":
                self.out.append("\n```\n\n")
            elif tag in ("td", "th"):
                self.out.append(" ")
            elif tag in _BLOCKS:
                self._new_line(2 if tag == "p" or tag[0] == "h" else 1)
            elif tag == "a" and self._link is not None:
                start, address = self._link
                self._link = None
                text = " ".join("".join(self.out[start:]).split())
                if text:
                    self.out[start:] = [f"[{text}]({address})"]
            if region:
                self.ranges[region][-1][1] = len(self.out)
        return tag

    def handle_data(self, data):
        if self._open and self._open[-1][0] == "title" and not self._inside("svg"):
            self.title += data
            return
        if self._dropping or data.strip() == "¶":  # the link to a heading itself
            return
        if not self._inside("pre"):
            data = re.sub(r"\s+", " ", data)
            if not self.out or self.out[-1][-1:] in ("\n", " ", ""):
                data = data.lstrip(" ")
        if data:
            self.out.append(data)

    def close(self):
        super().close()
        while self._open:
            self._pop()


def urljoin_safe(base: str, address: str) -> str:
    try:
        return urljoin(base, address.strip())
    except ValueError:
        return ""
