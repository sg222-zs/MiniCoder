"""Text of PDF, Word and Excel files, with the place each part came from.

open_document() gives a one-line summary and an iterator of (label, text):
"page 3", "sheet Sales, rows 1-200". It is lazy, so reading the first pages of
a long file does not parse the rest. The read_document tool prints the
sections, and docsearch.py names the labels as the places of its hits.
preview() is for the user, who looks at the beginning of a file in the panel.

PDF needs pypdf and Excel openpyxl (pip install -e ".[docs]"). A .docx is a
zip of XML, and the part we need is small enough to read here.
"""

import datetime
import logging
import posixpath
import re
import time
import unicodedata
import zipfile
from collections.abc import Iterator
from pathlib import Path
from xml.etree import ElementTree

MAX_FILE = 50_000_000
MAX_UNPACKED = 300_000_000  # .docx and .xlsx are zip files, and a small one can unpack to gigabytes
ROWS = 200  # spreadsheet rows per section
SUFFIXES = (".pdf", ".docx", ".xlsx", ".xlsm")

NO_TEXT = "(no text on this page; it may be a scanned image)"
UNREADABLE = "(this page cannot be read: "
# Some PDFs contain "fi" as one character, or Chinese radicals that only look
# like the characters they stand for. Nobody would find these words
_LOOKALIKES = {
    code: unicodedata.normalize("NFKC", chr(code))
    for first, last in ((0x2E80, 0x2FDF), (0xF900, 0xFAFF), (0xFB00, 0xFB06)) for code in range(first, last + 1)
} | {0xA0: " ", 0xAD: None}  # no-break space, soft hyphen

Sections = Iterator[tuple[str, str]]


class DocumentError(Exception):
    """Text for the model: why the file cannot be read."""


def open_document(path: Path, pages: str | None = None, sheet: str | None = None) -> tuple[str, Sections]:
    """(summary, sections). Raises DocumentError, also while the sections are read."""
    suffix = path.suffix.lower()
    if suffix in (".doc", ".xls", ".ppt", ".pptx"):
        raise DocumentError(f"{suffix} files are not supported; save it as .pdf, .docx or .xlsx")
    if suffix not in SUFFIXES:
        raise DocumentError(f"not a PDF, Word or Excel file: {path.name}. Use read_file for text files")
    if pages is not None and suffix != ".pdf":
        raise DocumentError("'pages' works for PDF files only")
    if sheet is not None and suffix not in (".xlsx", ".xlsm"):
        raise DocumentError("'sheet' works for Excel files only")
    check(path)
    if suffix == ".pdf":
        return _open_pdf(path, pages)
    return _open_word(path) if suffix == ".docx" else _open_excel(path, sheet)


def check(path: Path, streamed: str = "none", most: int = MAX_FILE) -> None:
    """streamed: what begins like this is read bit by bit, or not at all, so it may be large."""
    if path.stat().st_size > most:
        raise DocumentError(f"the file is larger than {most // 1_000_000} MB")
    if path.suffix.lower() == ".pdf":
        return
    try:
        with zipfile.ZipFile(path) as archive:
            # zipfile never unpacks more than an entry declares, so the sum can be trusted
            if sum(entry.file_size for entry in archive.infolist() if not entry.filename.startswith(streamed)) > MAX_UNPACKED:
                raise DocumentError("the file unpacks to too much data")
    except zipfile.BadZipFile:
        raise DocumentError("the file is damaged or encrypted, or not what its name says") from None


# -- for the panel -------------------------------------------------------------------------

PREVIEWS = (".pdf", ".docx", ".pptx")  # tables have a way of their own, see host/tables.py
SHOWN_TEXT, SHOWN_PARTS = 1_000_000, 500  # characters; pages or slides
SHOWN_FILE = 1_000_000_000  # bytes. Most of a large one are pictures, which are not read here
SHOWN_SECONDS = 5.0  # some PDFs take a second for each page


def preview(path: Path) -> dict:
    """{"parts": [{"label", and one of "text", "markdown"}], "more": there is more than this}"""
    suffix = path.suffix.lower()
    if suffix == ".pptx":
        check(path, "ppt/media/", SHOWN_FILE)
        found = ({"label": label, "markdown": text} for label, text in _slides(path))
    else:
        check(path, "word/media/", SHOWN_FILE)
        _, sections = _open_pdf(path, None) if suffix == ".pdf" else _open_word(path)
        kind = "text" if suffix == ".pdf" else "markdown"
        found = ({"label": label, kind: _with_table_heads(text) if kind == "markdown" else text} for label, text in sections)
    parts, left, end = [], SHOWN_TEXT, time.monotonic() + SHOWN_SECONDS
    for part in found:
        if left <= 0 or len(parts) == SHOWN_PARTS or time.monotonic() > end:
            return {"parts": parts, "more": True}
        for key in {"text", "markdown"} & part.keys():
            part[key], left = part[key][:left], left - len(part[key])
        parts.append(part)
    return {"parts": parts, "more": left < 0}


def _with_table_heads(text: str) -> str:
    """In Markdown a table begins with a head and a line below it."""
    return "\n\n".join(_table(block.split("\n")) if block.startswith("| ") else block for block in text.split("\n\n"))


def _table(rows: list[str]) -> str:
    return "\n".join([rows[0], "|" + " --- |" * max(1, rows[0].count(" | ") + 1), *rows[1:]])


# -- PDF -----------------------------------------------------------------------------------


def _open_pdf(path: Path, pages: str | None) -> tuple[str, Sections]:
    try:
        import pypdf
    except ImportError:
        raise DocumentError('reading PDF files needs an extra package: pip install -e ".[docs]"') from None
    logging.getLogger("pypdf").setLevel(logging.CRITICAL)  # it comments on every oddity of a file
    try:
        reader = pypdf.PdfReader(path)
        if reader.is_encrypted and not reader.decrypt(""):
            raise DocumentError("the PDF is protected by a password")
        total = len(reader.pages)
    except DocumentError:
        raise
    except Exception as e:  # noqa: BLE001 -- a damaged file can fail anywhere in the parser
        raise DocumentError(f"cannot read this PDF: {type(e).__name__}: {e}") from None
    first, last = _page_range(pages, total)

    def sections():
        for number in range(first, last + 1):
            try:
                text = reader.pages[number - 1].extract_text().translate(_LOOKALIKES).strip()
            except Exception as e:  # noqa: BLE001 -- as above; other pages may be fine
                text = f"{UNREADABLE}{type(e).__name__}: {e})"
            yield f"page {number}", text or NO_TEXT

    return f"PDF, {total} page{'s' * (total != 1)}", sections()


def _page_range(pages: str | None, total: int) -> tuple[int, int]:
    """"3", "3-7" or "12-"."""
    if pages is None:
        return 1, total
    match = re.fullmatch(r"\s*(\d+)\s*(?:(-)\s*(\d*))?\s*", str(pages))
    if not match:
        raise DocumentError(f"cannot understand pages {pages!r}; write 3, 3-7 or 12-")
    first = int(match[1])
    last = first if not match[2] else int(match[3]) if match[3] else total
    if not 1 <= first <= total or last < first:
        raise DocumentError(f"no such pages: {pages}; the document has {total}")
    return first, min(last, total)


# -- Word ----------------------------------------------------------------------------------

_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_MATH = "{http://schemas.openxmlformats.org/officeDocument/2006/math}"
_FALLBACK = "{http://schemas.openxmlformats.org/markup-compatibility/2006}Fallback"


def _open_word(path: Path) -> tuple[str, Sections]:
    try:
        with zipfile.ZipFile(path) as archive:
            body = ElementTree.fromstring(archive.read("word/document.xml")).find(f"{_W}body")
            levels = _heading_levels(archive)
    except (KeyError, ElementTree.ParseError, zipfile.BadZipFile, RuntimeError, NotImplementedError) as e:
        raise DocumentError(f"cannot read this Word file: {e}") from None
    blocks = list(_word_blocks(body, levels)) if body is not None else []
    return "Word document", iter([("", "\n\n".join(blocks) or "(no text)")])


def _heading_levels(archive: zipfile.ZipFile) -> dict[str, int]:
    """Style ID -> heading level. IDs differ between languages of Word ("1" in
    a Chinese one), the names behind them do not."""
    if "word/styles.xml" not in archive.namelist():
        return {}
    levels = {}
    for style in ElementTree.fromstring(archive.read("word/styles.xml")).iter(f"{_W}style"):
        name = style.find(f"{_W}name")
        match = re.fullmatch(r"(?:heading ([1-6])|(title))", (name.get(f"{_W}val") or "").lower()) if name is not None else None
        if match:
            levels[style.get(f"{_W}styleId")] = int(match[1] or 1)
    return levels


def _word_blocks(parent, levels: dict[str, int]) -> Iterator[str]:
    for element in parent:
        if element.tag == f"{_W}p":
            text = _word_text(element).strip()
            if not text:
                continue
            style = element.find(f"{_W}pPr/{_W}pStyle")
            level = levels.get(style.get(f"{_W}val")) if style is not None else None
            if level:
                text = f"{'#' * level} {text}"
            elif element.find(f"{_W}pPr/{_W}numPr") is not None:
                text = f"- {text}"
            yield text
        elif element.tag == f"{_W}tbl":
            rows = []
            for row in element.iter(f"{_W}tr"):
                cells = [" ".join(_word_text(cell).split()) for cell in row.findall(f"{_W}tc")]
                rows.append("| " + " | ".join(cells) + " |")
            yield "\n".join(rows)
        elif element.tag != f"{_W}sectPr":
            yield from _word_blocks(element, levels)  # content controls, tracked insertions


def _word_text(element) -> str:
    parts = []
    for child in element:
        if child.tag in (f"{_W}t", f"{_MATH}t"):
            parts.append(child.text or "")
        elif child.tag == f"{_W}tab":
            parts.append("\t")
        elif child.tag in (f"{_W}br", f"{_W}cr"):
            parts.append("\n")
        elif child.tag not in (_FALLBACK, f"{_W}pPr"):  # a text box appears twice, once as its own fallback
            parts.append(_word_text(child))
            if child.tag == f"{_W}p":
                parts.append("\n")
    return "".join(parts)


# -- Excel ---------------------------------------------------------------------------------


def openpyxl():
    try:
        import openpyxl as module
    except ImportError:
        raise DocumentError('reading Excel files needs an extra package: pip install -e ".[docs]"') from None
    return module


def _open_excel(path: Path, sheet: str | None) -> tuple[str, Sections]:
    module = openpyxl()

    def load(values: bool):
        try:
            return module.load_workbook(path, read_only=True, data_only=values)
        except Exception as e:  # noqa: BLE001 -- a damaged file can fail anywhere in the parser
            raise DocumentError(f"cannot read this Excel file: {type(e).__name__}: {e}") from None

    book = load(values=True)
    names = [ws.title for ws in book.worksheets]
    hidden = {ws.title for ws in book.worksheets if ws.sheet_state != "visible"}
    book.close()
    if sheet is not None and sheet not in names:
        raise DocumentError(f"no sheet {sheet!r}; there are: {', '.join(names)}")

    def sections():
        # values are what Excel computed and saved last. A file written by a
        # program has none, so its formulas are shown instead of empty cells
        values, formulas = load(values=True), load(values=False)
        try:
            for name in [sheet] if sheet is not None else names:
                label = f"sheet {name}{' (hidden)' if name in hidden else ''}"
                for ws in (values[name], formulas[name]):
                    ws.reset_dimensions()  # the size some programs write is wrong
                lines, first, number, empty = [], 1, 0, True
                for number, (row, source) in enumerate(
                    zip(values[name].iter_rows(values_only=True), formulas[name].iter_rows(values_only=True)), 1,
                ):
                    cells = [cell(f if v is None else v) for v, f in zip(row, source)]
                    while cells and not cells[-1]:
                        cells.pop()
                    if cells:
                        lines.append(f"{number}: " + " | ".join(cells))
                    if len(lines) == ROWS:
                        yield f"{label}, rows {first}-{number}", "\n".join(lines)
                        lines, first, empty = [], number + 1, False
                if lines:
                    yield f"{label}, rows {first}-{number}", "\n".join(lines)
                elif empty:
                    yield label, "(empty)"
        except DocumentError:
            raise
        except Exception as e:  # noqa: BLE001 -- as above
            raise DocumentError(f"cannot read this Excel file: {type(e).__name__}: {e}") from None
        finally:
            values.close()
            formulas.close()

    return f"Excel workbook, sheets: {', '.join(names)}", sections()


def cell(value) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime.datetime) and value.time() == datetime.time():
        value = value.date()
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return " ".join(str(value).split())


# -- PowerPoint, only for the panel so far ---------------------------------------------------

_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_P = "{http://schemas.openxmlformats.org/presentationml/2006/main}"
_LINK = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"


def _slides(path: Path) -> Iterator[tuple[str, str]]:
    """The texts of each slide, in the order in which they are shown."""
    try:
        with zipfile.ZipFile(path) as archive:
            links = {link.get("Id"): posixpath.normpath(posixpath.join("ppt", link.get("Target") or ""))
                     for link in ElementTree.fromstring(archive.read("ppt/_rels/presentation.xml.rels"))}
            shown = ElementTree.fromstring(archive.read("ppt/presentation.xml")).iter(f"{_P}sldId")
            for number, slide in enumerate(shown, 1):
                name = links[slide.get(_LINK)].lstrip("/")
                yield f"slide {number}", "\n\n".join(_slide_blocks(ElementTree.fromstring(archive.read(name)))) or "(no text)"
    except (KeyError, ElementTree.ParseError, zipfile.BadZipFile, RuntimeError, NotImplementedError) as e:
        raise DocumentError(f"cannot read this PowerPoint file: {e}") from None


def _slide_blocks(slide) -> Iterator[str]:
    def said(element) -> str:
        return "".join("\n" if e.tag == f"{_A}br" else e.text or "" for e in element.iter() if e.tag in (f"{_A}t", f"{_A}br"))

    def texts(element) -> list[str]:
        return [text for p in element.iter(f"{_A}p") if (text := said(p).strip())]

    for shape in slide.iter():
        if shape.tag == f"{_P}sp":
            place = shape.find(f"{_P}nvSpPr/{_P}nvPr/{_P}ph")
            if place is not None and place.get("type") in ("title", "ctrTitle"):
                yield from (f"## {' '.join(text.split())}" for text in texts(shape))
            elif found := texts(shape):
                yield "\n".join(f"- {text}" for text in found) if len(found) > 1 else found[0]
        elif shape.tag == f"{_A}tbl":
            yield _table(["| " + " | ".join(" ".join(" ".join(texts(cell)).split()) for cell in row.findall(f"{_A}tc")) + " |"
                          for row in shape.iter(f"{_A}tr")] or ["|  |"])
