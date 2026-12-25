"""Pictures and documents that come with a message, and pictures a tool opened.

The model sees a picture itself. A document is opened for it, before its first
word: whether to read what the user sent is not left to the model, which may
believe that it knows the answer. Claude Code does the same with files named by
@. Of a long document it gets the beginning, and reads on with its tools.

The content of a message stays a plain string. What belongs to it stands next
to it, as paths:

    {"role": "user",
     "content": "[Attached image: shot.png, saved as /…/1f0c.png]\\n\\nfix this",
     "attachments": [{"name": "shot.png", "kind": "image", "path": "/…/1f0c.png"}]}

The text of a document is kept there too, as "text". So whatever treats messages
as text (compaction, memory, goal, search) needs no change and sees only what
the user wrote, the session file stays small, and a message that loses its picture still
says what was there and where. Only LLM turns this into what the API wants, right
before it sends a request: to_api(). It also drops "added", the mark of a message
that the user sent while a turn ran (Agent._deliver_messages): some services refuse
fields they do not know.

Files are kept in ~/.minicoder/uploads/<session>/ under a name made from their
content. The type is read from the content too. The name somebody gave a file
is only ever shown.
"""

import base64
import contextlib
import hashlib
import io
import os
import re
import time
import zipfile
from pathlib import Path

from .notes import quote

UPLOADS = Path.home() / ".minicoder" / "uploads"
MAX_IMAGE = 5_000_000  # bytes. Every picture is sent again with every request, and uploads are slow
MAX_IMAGES_SENT = 5_000_000  # all pictures of one request together
# and how many, if nobody has asked the service, see vision.py. A relay of DeepSeek takes out all but the latest 8 without a word (2026-12-24):
# what the model believes to have seen is gone then, and with every new picture the cache ends at the one that has just gone
MAX_PICTURES = 8
KEPT_WINDOWS = 2  # of a window (tools/computer.py) only the last ones say how it is now: so the old ones go less often, and the cache holds longer
MAX_DOCUMENT = 50_000_000
MAX_COUNT = 10  # per message
MAX_OPENED = 20_000  # characters of documents that go along with a message, as much as read_document shows at once
BEGINNING = 2_000  # of a document that does not fit

MIME = {".png": "image/png", ".jpg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp"}
_DOCUMENTS = (".pdf", ".docx", ".xlsx")
# these names promise something that the content must keep. Any other is taken for text
_BINARY_SUFFIXES = {*MIME, ".jpeg", *_DOCUMENTS, ".xlsm"}
_CONTROL = re.compile(rb"[\x00-\x08\x0e-\x1a\x1c-\x1f]")  # not in text; \x1b begins terminal colors
_ID = re.compile(r"[0-9a-f]{20}\.[a-z0-9]{1,10}")


class TooLarge(ValueError):
    pass


class ToolResult(str):
    """The text result of a tool, with what the text alone does not say: pictures
    to show, and whether it worked (ok or error), as the tool itself knows it.
    `shown` is for the window, where the user should see more than the model needs to
    read again, like the diff of an edit. The model reads only the text. A plain str has no status: events.tool_status
    then judges it by its words, as it does for saved conversations."""

    attachments: tuple[dict, ...] = ()
    status: str | None = None
    background_id: str | None = None
    exit_code: int | None = None
    error_kind: str | None = None
    shown: str | None = None

    def __new__(
        cls,
        text: str,
        attachments=(),
        status: str | None = None,
        *,
        background_id=None,
        exit_code=None,
        error_kind: str | None = None,
        shown: str | None = None,
    ):
        result = super().__new__(cls, text)
        result.attachments = tuple(attachments)
        result.status = status
        result.background_id = background_id
        result.exit_code = exit_code
        result.error_kind = error_kind
        result.shown = shown
        return result


def failed(text: str, *, error_kind: str | None = None) -> ToolResult:
    return ToolResult(text, status="error", error_kind=error_kind)


# -- files --------------------------------------------------------------------------


def folder(session_id: str) -> Path:
    return UPLOADS / session_id


def session_paths(session_id: str) -> list[Path]:
    """What goes when the conversation is deleted, see session.delete_session()."""
    return [folder(session_id)]


def image_suffix(head: bytes) -> str | None:
    """What kind of picture begins like this, if any."""
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if head.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if head.startswith((b"GIF87a", b"GIF89a")):
        return ".gif"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return ".webp"
    return None


def store(data: bytes, name: str, where: Path) -> dict:
    """Keep an uploaded file. Returns its attachment. Raises ValueError for
    something no tool can read, and OSError."""
    claimed = os.path.splitext(name)[1].lower()
    suffix = image_suffix(data) or _document_suffix(data, claimed)
    if len(data) > (MAX_IMAGE if suffix in MIME else MAX_DOCUMENT):
        raise TooLarge("the file is too large")
    if suffix is None:
        if claimed in _BINARY_SUFFIXES:
            raise ValueError(f"the content is not what the name says ({claimed})")
        data = _as_utf8(data)
        suffix = claimed if re.fullmatch(r"\.[a-z0-9]{1,10}", claimed) else ".txt"
    elif claimed in _BINARY_SUFFIXES and (claimed in (*MIME, ".jpeg")) != (suffix in MIME):
        raise ValueError(f"the content is not what the name says ({claimed})")
    return _keep(data, suffix, name, where)


def open_image(path: Path, where: Path) -> dict | None:
    """The attachment for a picture on this computer, or None if it is none.
    It is copied: the model has seen this version, also if the file changes."""
    with path.open("rb") as f:
        head = f.read(16)
        suffix = image_suffix(head)
        if suffix is None:
            return None
        if path.stat().st_size > MAX_IMAGE:
            raise TooLarge(f"the picture is larger than {MAX_IMAGE // 1_000_000} MB; make a smaller copy and open that")
        return _keep(head + f.read(MAX_IMAGE), suffix, path.name, where)


def resolve(items, where: Path | None) -> list[dict]:
    """The attachments a client names by {"id", "name"}. Raises ValueError. `optional`: the
    message can do without this picture if the model cannot see it."""
    if not isinstance(items, list) or len(items) > MAX_COUNT:
        raise ValueError(f"'attachments' must be a list of at most {MAX_COUNT} files")
    if items and where is None:
        raise ValueError("this session does not take attachments (MINICODER_UPLOADS)")
    found = []
    for item in items:
        id, name = (item.get("id"), item.get("name")) if isinstance(item, dict) else (None, None)
        path = stored(id, where)
        if path is None:
            raise ValueError(f"no file was uploaded as {id!r}")
        found.append({**_attachment(path, name if isinstance(name, str) else path.name), **({"optional": True} if item.get("optional") is True else {})})
    return found


def stored(id, where: Path) -> Path | None:
    """The file with this id. Anything that is not an id, a path say, finds nothing."""
    if not isinstance(id, str) or not _ID.fullmatch(id):
        return None
    path = where / id
    return path if path.is_file() else None


def open_documents(attachments) -> list[dict]:
    """The same attachments, with what the model gets to see of each document."""
    from . import docsearch  # not above: most messages have no files

    opened, room = [], MAX_OPENED
    for a in attachments:
        if a["kind"] == "image":
            opened.append(a)
            continue
        path = Path(a["path"])
        try:
            text, size = docsearch.whole_text(path) if docsearch.is_document(path) else (path.read_text(encoding="utf-8"), "")
        except (docsearch.DocumentError, ValueError, OSError) as e:
            opened.append({**a, "text": f"[{a['name']} could not be read: {e}. Tell the user]", "read": "failed"})
            continue
        if len(text) <= room:
            room -= len(text)
            opened.append({**a, "text": f"[All of {a['name']}. There is no need to open it again]\n{_quote(text, path)}", "read": "all"})
            continue
        size = f"{size}, " * bool(size) + f"{len(text):,} characters"
        tools = "find the places that matter with grep, or read on with read_document" if docsearch.is_document(path) \
            else "find the places that matter with grep, or read on with read_file"
        opened.append({**a, "read": "part", "text": (
            f"[Only the beginning of {a['name']} ({size}). What the user wants to know is probably further on. "
            f"Before you answer, {tools}: {path}]\n{_quote(text[:BEGINNING], path)}")})
    return opened


def _quote(text: str, path: Path) -> str:
    from .tools.base import quote_untrusted  # the tools import this module

    # the name is made from the content, so the content cannot contain it; and unlike
    # a random one it stays the same in every request, which the service can then cache
    return quote_untrusted(text or "(empty)", "file", path.name, tag=f"file-{path.stem}")


def public(attachments) -> list[dict]:
    """For clients: an id instead of the path. `read` says how much of a document the model was given."""
    return [{"id": Path(a["path"]).name, "name": a["name"], "kind": a["kind"], **({"read": a["read"]} if "read" in a else {})}
            for a in attachments]


def _keep(data: bytes, suffix: str, name: str, where: Path) -> dict:
    path = where / (hashlib.sha256(data).hexdigest()[:20] + suffix)
    if not path.exists():
        where.mkdir(parents=True, exist_ok=True, mode=0o700)
        temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        try:
            temporary.write_bytes(data)
            os.replace(temporary, path)
        finally:
            with contextlib.suppress(OSError):
                temporary.unlink()
    return _attachment(path, name)


def _attachment(path: Path, name: str) -> dict:
    # the name becomes part of a prompt: one line, nothing invisible, no directories
    name = "".join(c if c.isprintable() else " " for c in name).replace("\\", "/").split("/")[-1]
    return {"name": " ".join(name.split())[:120] or path.name,
            "kind": "image" if path.suffix in MIME else "file", "path": str(path)}


def _document_suffix(data: bytes, claimed: str) -> str | None:
    # some PDFs begin with a few other bytes, and some texts are about PDFs
    if data.startswith(b"%PDF-") or (claimed == ".pdf" and b"%PDF-" in data[:1024]):
        return ".pdf"
    if data.startswith(b"PK\x03\x04"):
        with contextlib.suppress(zipfile.BadZipFile, ValueError, NotImplementedError):
            names = set(zipfile.ZipFile(io.BytesIO(data)).namelist())
            return ".docx" if "word/document.xml" in names else ".xlsx" if "xl/workbook.xml" in names else None
    return None


def _as_utf8(data: bytes) -> bytes:
    """read_file expects UTF-8; text files from Windows often are not."""
    encodings = ("utf-16",) if data.startswith((b"\xff\xfe", b"\xfe\xff")) else ("utf-8-sig", "gb18030")
    if encodings == ("utf-16",) or not _CONTROL.search(data):
        for encoding in encodings:
            with contextlib.suppress(UnicodeDecodeError):
                return data.decode(encoding).encode("utf-8")
    raise ValueError("not a picture, a PDF, Word or Excel file, or text")


# -- messages -------------------------------------------------------------------------


def note(message: dict) -> str:
    """The lines in front of a user's text that stand for what came with it."""
    if message.get("role") != "user":
        return ""
    lines = []
    for a in message.get("attachments") or ():
        if a["kind"] == "image":
            lines.append(f"[Attached image: {a['name']}, saved as {a['path']}]")
        else:
            tool = "read_document" if a["path"].endswith(_DOCUMENTS) else "read_file"
            lines.append(f"[Attached file: {a['name']}, saved as {a['path']}, which {tool} opens]")
    return "\n".join(lines)


def user_message(text: str, attachments=()) -> dict:
    message = {"role": "user", "content": quote(text)}  # it may have been pasted from anywhere
    if attachments:
        message["attachments"] = list(attachments)
        message["content"] = "\n\n".join(filter(None, (note(message), message["content"])))
    return message


def tool_message(call_id: str, result: str) -> dict:
    message = {"role": "tool", "tool_call_id": call_id, "content": quote(result)}
    if isinstance(result, ToolResult) and result.attachments:
        message["attachments"] = list(result.attachments)
    return message


def typed_text(message: dict) -> str:
    """What the user wrote, without the lines we added."""
    return message["content"].removeprefix(note(message)).removeprefix("\n\n") if message.get("attachments") \
        else message["content"]


def document_texts(message: dict) -> list[str]:
    return [a["text"] for a in message.get("attachments") or () if "text" in a]


def images(message: dict) -> list[dict]:
    return [a for a in message.get("attachments") or () if a["kind"] == "image"]


# -- requests ---------------------------------------------------------------------------


def stamp(messages: list[dict]) -> None:
    """When each one came, for those that are new since the last time: called before and after each step of a turn. None: nobody knows."""
    now = int(time.time())
    for m in reversed(messages):
        if "at" in m:
            break
        m["at"] = now


# spent: what a step of the model has taken; ms, review: how long a call ran, and what the review said. For the export
_LOCAL = frozenset({"added", "user_quotes", "source_id", "task_scope", "pins", "pin_change", "at", "spent", "ms", "review"})


def to_api(messages: list[dict], blind: bool = False, refused: dict[str, str] | None = None, apart: bool = False,
           most: int = MAX_PICTURES) -> tuple[list[dict], set[str]]:
    """The messages as the API wants them, and the paths of the pictures in them.
    Documents stand in front of what the user wrote about them.

    A picture that cannot go along is replaced by the reason, so that the model
    says so instead of guessing: the model is `blind`, the service `refused` this
    one ({path: why}, or noted in the attachment), or they have used up the room.
    apart: pictures of tool results follow in a message of the user, most: so many at once, see vision.py."""
    if not any(m.get("attachments") for m in messages):  # nearly always
        marked = any(not _LOCAL.isdisjoint(m) for m in messages)
        return ([_unmarked(m) for m in messages] if marked else messages), set()
    refused, sent, out = refused or {}, set(), []
    crowded, later = set() if blind else _no_room(messages, refused, most), []
    for n, message in enumerate(messages):
        parts, missing = [], []
        if later and message["role"] != "tool":  # nothing may come between the results of one reply
            out.append(_apart(later))
            later = []
        for k, a in enumerate(images(message)):
            path, data, why = a["path"], b"", ""
            if blind:
                why = "this model cannot see pictures"
            elif problem := a.get("refused") or refused.get(path):
                why = f"the model service did not accept it: {problem}"
            elif (n, k) in crowded:
                why = (f"left out, since there is room for {most} pictures and {MAX_IMAGES_SENT // 1_000_000} MB at once. If you still need it, open it again with "
                       f"read_file, at most {max(1, most // 2)} at a time, and write down what each shows before you open more: {path}")
            else:
                try:
                    data = Path(path).read_bytes()
                except OSError:
                    why = "the file is gone"
            if why:
                missing.append(f"[You do not see the picture {a['name']}: {why}. Do not guess what it shows]")
                continue
            sent.add(path)
            url = f"data:{MIME[Path(path).suffix]};base64,{base64.b64encode(data).decode()}"
            parts.append({"type": "image_url", "image_url": {"url": url}})
        if message.get("attachments"):
            text = "\n\n".join([*document_texts(message), "\n".join([message["content"], *missing])])
            message = {k: v for k, v in message.items() if k != "attachments"}
            if apart and parts and message["role"] == "tool":
                text += "\n[The pictures of this result come after the results]"
                later += parts
                parts = []
            message["content"] = [{"type": "text", "text": text}, *parts] if parts else text
        out.append(_unmarked(message))
    return [*out, _apart(later)] if later else out, sent


def _apart(pictures: list[dict]) -> dict:
    return {"role": "user", "content": [{"type": "text", "text": "[The pictures of the tool results above, in their order. This is not a message from the user]"}, *pictures]}


def _no_room(messages: list[dict], refused: dict[str, str], most: int = MAX_PICTURES) -> set[tuple[int, int]]:
    """Which pictures are left out, as (message, picture in it), because all of them would be too much.

    When they are, the older ones go until half of the room is free. One out for each new one would
    change an old message in every request, and the service would find nothing after it in its cache.
    Only what stands before a picture decides, so the same ones are left out the next time."""
    kept, out, used = [], set(), 0
    for n, message in enumerate(messages):
        for k, a in enumerate(images(message)):
            if a.get("refused") or a["path"] in refused:
                continue
            with contextlib.suppress(OSError):  # it is gone
                kept.append((n, k, os.path.getsize(a["path"])))
                used += kept[-1][2]
        of_tools = [picture for picture in kept if messages[picture[0]].get("role") == "tool"]
        if len(kept) > most and of_tools and of_tools[0][0] < n:  # those of the user stay, and those just added
            windows = all(images(messages[p[0]])[p[1]].get("name") == "window.png" for p in of_tools)
            for picture in [p for p in of_tools if p[0] < n][:len(kept) - (KEPT_WINDOWS if windows else most // 2)]:
                kept.remove(picture)
                out.add(picture[:2])
                used -= picture[2]
        if used > MAX_IMAGES_SENT:
            while used > (MAX_IMAGES_SENT // 2 if kept[0][0] < n else MAX_IMAGES_SENT):  # those just added stay if they can
                *place, size = kept.pop(0)
                out.add(tuple(place))
                used -= size
    return out


def _unmarked(message: dict) -> dict:
    if not _LOCAL.isdisjoint(message):
        return {k: v for k, v in message.items() if k not in _LOCAL}
    return message
