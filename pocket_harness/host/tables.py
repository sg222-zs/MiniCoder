"""CSV and Excel files for the panel, a page of rows at a time.

A table can have a million rows. Reading all of it would keep this program busy and fill its
memory, and the window could not draw it. So the window asks for the next page when the
user has scrolled that far, and says where the last one ended (`next`).

- CSV: `next` is a place in the file, so nothing has to be remembered between two pages.
- Excel: `next` is a row. The file has to be read from its beginning, so the one that was
  looked at last stays open for a while. It is read into memory: on Windows, an open file
  could not be saved by Excel.
"""

import csv
import io
import re
import threading
import time
from collections.abc import Iterator
from pathlib import Path

from .. import documents

SUFFIXES = (".csv", ".tsv", ".xlsx", ".xlsm")
PAGE_ROWS, PAGE_CELLS, PAGE_TEXT, PAGE_SECONDS = 1000, 30_000, 1_000_000, 1.0  # whichever comes first ends a page
MAX_COLUMNS = 200
MAX_CELL = 1000  # characters
MAX_LINE = 1_000_000  # bytes
MAX_EXCEL = 200_000_000  # bytes. It is held in memory while it is looked at
MAX_BLANK = 2000  # rows in a row. Excel keeps a million of them if somebody has given a whole column a color
WITH_FORMULAS = 3_000_000  # bytes. See _Book
KEEP_OPEN = 120  # seconds


def read(path: Path, sheet: str | None = None, at: int = 0, stamp: str | None = None) -> dict:
    """{"rows", "next": where to go on, None at the end, "stamp", "sheets", "sheet", "wide": there are more columns}.
    stamp: of the page before. If the file has changed since, the first page comes again: `from` is 0 then.
    Raises ValueError."""
    if sheet is not None and not isinstance(sheet, str) or not isinstance(at, int) or at < 0:
        raise ValueError("no such place in the table")
    info = path.stat()
    now = f"{info.st_mtime_ns}-{info.st_size}"
    if stamp is not None and stamp != now:
        at = 0
    try:
        page = _csv_page(path, at) if path.suffix.lower() in (".csv", ".tsv") else _excel_page(path, now, sheet, at)
    except documents.DocumentError as e:
        raise ValueError(str(e)) from None
    return {"sheets": [], "sheet": None, **page, "from": at, "stamp": now}


class _Page:
    """Takes rows until it is full."""

    def __init__(self):
        self.rows: list[list[str]] = []
        self.wide = False
        self._cells = self._text = 0
        self._end = time.monotonic() + PAGE_SECONDS

    def add(self, row: list[str]) -> None:
        self.wide = self.wide or len(row) > MAX_COLUMNS
        row = [cell if len(cell) <= MAX_CELL else cell[:MAX_CELL] + "…" for cell in row[:MAX_COLUMNS]]
        self.rows.append(row)
        self._cells += len(row)
        self._text += sum(map(len, row))

    @property
    def full(self) -> bool:
        return len(self.rows) >= PAGE_ROWS or self._cells >= PAGE_CELLS or self._text >= PAGE_TEXT or time.monotonic() > self._end


# -- CSV -----------------------------------------------------------------------------------


def _csv_page(path: Path, at: int) -> dict:
    page = _Page()
    with path.open("rb") as f:
        head = f.read(65_536)
        if b"\0" in head:
            raise ValueError("not a table: it is no text")
        encoding, begin = _encoding(head), 3 if head.startswith(b"\xef\xbb\xbf") else 0
        first = head[begin:].split(b"\n", 1)[0].decode(encoding, "replace")
        mark = "\t" if path.suffix.lower() == ".tsv" else max(",;\t|", key=first.count)
        at = max(at, begin)
        f.seek(at)

        def lines() -> Iterator[str]:
            while line := f.readline(MAX_LINE):
                yield line.decode(encoding, "replace")

        while not page.full:
            start = f.tell()
            try:
                # a new reader for each row: it takes just the lines that belong to it, so f stands where the next begins
                row = next(csv.reader(lines(), delimiter=mark), None)
            except csv.Error:  # a quotation mark that is never closed: only this line then, as it is
                f.seek(start)
                row = f.readline(MAX_LINE).decode(encoding, "replace").rstrip("\r\n").split(mark)
            if row is None:
                return {"rows": page.rows, "wide": page.wide, "next": None}
            if any(row):
                page.add(row)
        after = f.tell()
        return {"rows": page.rows, "wide": page.wide, "next": after if f.read(1) else None}


def _encoding(head: bytes) -> str:
    """UTF-8, or what a Chinese Excel writes."""
    for encoding in ("utf-8", "gb18030"):
        try:
            head.decode(encoding)
        except UnicodeDecodeError as e:
            if len(head) - e.start < 4 and len(head) == 65_536:
                return encoding  # only the last character is cut
        else:
            return encoding
    return "latin-1"


# -- Excel ---------------------------------------------------------------------------------


class _Book:
    """An open workbook, and how far each of its sheets has been read.

    The values are what Excel has computed and saved. A file written by a program has none; there the
    formula is shown. For that the file is read twice, which is done only while it is small."""

    def __init__(self, path: Path, stamp: str):
        self.path, self.stamp = path, stamp
        openpyxl = documents.openpyxl()
        documents.check(path, "xl/worksheets/", MAX_EXCEL)
        data = path.read_bytes()
        self._books = []
        for values in (True, False)[:2 if len(data) <= WITH_FORMULAS else 1]:
            try:
                self._books.append(openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=values))
            except Exception as e:  # noqa: BLE001 -- a damaged file can fail anywhere in the parser
                raise documents.DocumentError(f"cannot read this Excel file: {type(e).__name__}: {e}") from None
        self.sheets = [ws.title for ws in self._books[0].worksheets]
        self._at: dict[str, tuple[int, Iterator]] = {}

    def rows(self, sheet: str, at: int) -> Iterator[list[str]]:
        """From this row on. Going on where the last page ended costs nothing."""
        position, rows = self._at.get(sheet, (0, None))
        if rows is None or position > at:
            position, rows = 0, self._read(sheet)
        for row in rows:
            position += 1
            self._at[sheet] = (position, rows)
            if position > at:
                yield row

    def _read(self, sheet: str) -> Iterator[list[str]]:
        found = [book[sheet] for book in self._books]
        for ws in found:
            ws.reset_dimensions()  # the size some programs write is wrong
        for row in zip(*(ws.iter_rows(values_only=True) for ws in found)):
            values, formulas = row if len(row) == 2 else (row[0], None)
            shown = [_cell(value if value is not None or formulas is None else formulas[i] if i < len(formulas) else None)
                     for i, value in enumerate(values[:MAX_COLUMNS + 1])]
            while shown and not shown[-1]:
                shown.pop()
            yield shown

    def close(self) -> None:
        for book in self._books:
            book.close()


_lock = threading.Lock()
_open: _Book | None = None
_timer: threading.Timer | None = None


def _excel_page(path: Path, stamp: str, sheet: str | None, at: int) -> dict:
    global _open, _timer
    with _lock:
        if _timer is not None:
            _timer.cancel()
        if _open is None or (_open.path, _open.stamp) != (path, stamp):
            _forget()
            _open = _Book(path, stamp)
        book = _open
        _timer = threading.Timer(KEEP_OPEN, _close)
        _timer.daemon = True
        _timer.start()
        if not book.sheets:
            raise ValueError("this workbook has no sheet with cells")
        sheet = sheet if sheet in book.sheets else book.sheets[0]
        page, blank, end = _Page(), 0, None
        try:
            for row in book.rows(sheet, at):
                page.add(row)
                blank = 0 if row else blank + 1
                if blank >= MAX_BLANK:
                    break
                if page.full and not blank:
                    end = at + len(page.rows)
                    break
        except Exception as e:  # noqa: BLE001 -- as above
            _forget()
            raise ValueError(f"cannot read this Excel file: {type(e).__name__}: {e}") from None
        while end is None and page.rows and not page.rows[-1]:
            page.rows.pop()
        return {"rows": page.rows, "wide": page.wide, "next": end, "sheets": book.sheets, "sheet": sheet}


def _forget() -> None:
    global _open
    if _open is not None:
        _open.close()
        _open = None


def _close() -> None:
    with _lock:
        _forget()


def _cell(value) -> str:
    # 0.1 + 0.2 is 0.30000000000000004: nobody means that, and Excel does not show it
    return documents.cell(float(f"{value:.12g}") if isinstance(value, float) and re.search(r"\d", str(value)) else value)
