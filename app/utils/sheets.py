"""CSV and Excel bytes to columns and rows, mechanically. Formulas give the value the
file was saved with, never recalculated."""

from __future__ import annotations

import csv
import io
import zipfile
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from datetime import date, datetime, time
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile

from defusedxml.common import DefusedXmlException
from lxml.etree import LxmlError
from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException

Cell = str | int | float | None

# Far more than any honest Word or Excel file unpacks to.
MAX_UNPACKED_BYTES = 50 * 1024 * 1024
MAX_COLUMNS = 50
MAX_SHEETS = 20
MAX_CELL_CHARS = 500


class UnreadableSheet(Exception):
    """Damaged, locked or hostile. Carries nothing of the file."""


@dataclass
class Sheet:
    name: str
    columns: list[str]
    rows: list[list[Cell]] = field(default_factory=list)


@dataclass
class Sheets:
    sheets: list[Sheet] = field(default_factory=list)
    # What was left out or could not be read, for the person.
    cut: bool = False
    unsaved_formulas: bool = False


def storable(text: str) -> str:
    """Without NUL and half characters, which Postgres and JSON refuse."""
    return text.replace("\x00", "").encode("utf-8", "ignore").decode()


def _cell(value: object) -> Cell:
    if value is None or isinstance(value, int | float) and not isinstance(value, bool):
        return value
    if isinstance(value, datetime):
        midnight = value.time() == time.min
        return value.date().isoformat() if midnight else value.isoformat(sep=" ")
    if isinstance(value, date | time):
        return value.isoformat()
    return storable(str(value)).strip()[:MAX_CELL_CHARS] or None


def _columns(first: list[Cell]) -> list[str]:
    names: list[str] = []
    for at, value in enumerate(first, start=1):
        name = base = str(value) if value is not None else f"Column {at}"
        copy = 2
        while name in names:
            name, copy = f"{base} ({copy})", copy + 1
        names.append(name)
    return names


def _fill(out: Sheets, name: str, rows: Iterable[Iterable[object]], max_rows: int) -> None:
    """Adds the sheet, its first filled row as the column names. The limit is shared by all
    sheets of the file."""
    left = max_rows - sum(len(s.rows) for s in out.sheets)
    sheet: Sheet | None = None
    for raw in rows:
        values = list(raw)
        out.cut = out.cut or any(v is not None for v in values[MAX_COLUMNS:])
        cells = [_cell(v) for v in values[:MAX_COLUMNS]]
        if all(c is None for c in cells):
            continue
        if sheet is None:
            while cells[-1] is None:
                cells.pop()
            sheet = Sheet(name=storable(name)[:100], columns=_columns(cells))
            out.sheets.append(sheet)
            continue
        if len(sheet.rows) >= left:
            out.cut = True
            return
        # A row may be wider than the header: its extra cells get columns of their own.
        while len(cells) > len(sheet.columns) and cells[-1] is None:
            cells.pop()
        sheet.columns += [f"Column {n}" for n in range(len(sheet.columns) + 1, len(cells) + 1)]
        sheet.rows.append(cells)
    if sheet:
        width = len(sheet.columns)
        sheet.rows = [row + [None] * (width - len(row)) for row in sheet.rows]


def read_csv(data: bytes, max_rows: int) -> Sheets:
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        # Excel on Windows saves CSV in its own code page.
        text = data.decode("cp1252", errors="replace")
    if "\x00" in text:
        raise UnreadableSheet
    try:
        dialect: type[csv.Dialect] | csv.Dialect = csv.Sniffer().sniff(text[:8192], ",;\t|")
    except csv.Error:
        dialect = csv.excel
    out = Sheets()
    try:
        _fill(out, "Sheet", csv.reader(io.StringIO(text), dialect), max_rows)
    except csv.Error as exc:
        raise UnreadableSheet from exc
    return out


def check_unpacked(data: bytes, max_bytes: int = MAX_UNPACKED_BYTES) -> None:
    """Office files are zips: refuses one that unpacks to far more than it weighs."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as packed:
            size = sum(item.file_size for item in packed.infolist())
    except BadZipFile as exc:
        raise UnreadableSheet from exc
    if size > max_bytes:
        raise UnreadableSheet


def read_xlsx(data: bytes, max_rows: int) -> Sheets:
    out = Sheets()
    try:
        book = load_workbook(io.BytesIO(data), read_only=True, data_only=True, keep_links=False)
        try:
            for sheet in book.worksheets[:MAX_SHEETS]:
                # Some programs write a wrong size, which would hide the rows after it.
                sheet.reset_dimensions()
                _fill(out, sheet.title, _bounded(sheet.iter_rows(values_only=True)), max_rows)
            out.cut = out.cut or len(book.worksheets) > MAX_SHEETS
        finally:
            book.close()
        out.unsaved_formulas = _has_unsaved_formulas(data)
    # What openpyxl raises for a file that is not a workbook, is damaged or is hostile XML.
    except (
        BadZipFile, InvalidFileException, DefusedXmlException, ParseError, LxmlError,
        KeyError, ValueError, TypeError, IndexError, AttributeError, OSError, EOFError,
    ) as exc:  # fmt: skip
        raise UnreadableSheet from exc
    return out


# Rows looked at in one sheet, empty ones included.
_MAX_SCANNED = 100_000


def _bounded(rows: Iterator[tuple[object, ...]]) -> Iterator[tuple[object, ...]]:
    for _, row in zip(range(_MAX_SCANNED), rows, strict=False):
        yield row


def _has_unsaved_formulas(data: bytes) -> bool:
    """A formula with no saved value reads as empty; true when the file has one."""
    with zipfile.ZipFile(io.BytesIO(data)) as packed:
        for name in packed.namelist():
            if name.startswith("xl/worksheets/") and name.endswith(".xml"):
                body = packed.read(name)
                if b"</f><v></v>" in body or b"</f><v/>" in body or b"</f></c>" in body:
                    return True
                if b"</f><v />" in body:
                    return True
    return False
