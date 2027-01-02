"""A small A4 writer over pypdfium2, which the service already has: headings, wrapped text
and tables whose header repeats on each page. Text stays selectable.

The built-in fonts hold Western European letters only. Anything else is drawn as `UNKNOWN`,
and `Document.replaced` says that it happened."""

from __future__ import annotations

import ctypes
import io
import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field

import pypdfium2
import pypdfium2.raw as raw

from app.utils.images import pdfium_lock

Color = tuple[int, int, int]
INK: Color = (24, 28, 38)
MUTED: Color = (98, 106, 120)
GREEN: Color = (20, 118, 72)
RED: Color = (180, 40, 50)
ACCENT: Color = (37, 82, 214)
_LINE: Color = (221, 225, 232)
_SHADE: Color = (244, 246, 250)

PAGE_WIDTH, PAGE_HEIGHT = 595.28, 841.89
MARGIN = 48.0
WIDTH = PAGE_WIDTH - 2 * MARGIN
_BOTTOM = MARGIN + 14  # room for the page number
_LEADING = 1.38
_PAD = 5.0

UNKNOWN = "[?]"
_PLAIN = str.maketrans(
    {
        "•": "-",
        "·": "-",
        "−": "-",
        "‑": "-",
        "→": "->",
        "←": "<-",
        "≥": ">=",
        "≤": "<=",
        "≠": "!=",
        "≈": "~",
        "\xa0": " ",
        "\u202f": " ",
        "\u2009": " ",
        "\t": " ",
        "\xad": None,
        "\u200b": None,
        "\u200d": None,
        "\ufeff": None,
        "\ufe0f": None,
        "\x7f": None,
    }
)
# A run of letters the fonts do not have, with the spaces between them.
_UNDRAWABLE = re.compile(r"\x00(?:\s*\x00)*")
# Long words, such as web addresses, may break after these.
_BREAK = re.compile(r"(?<=[-/_.,:?&=])")


def _drawable(char: str) -> bool:
    if char == "\n":
        return True
    if ord(char) < 32:
        return False
    try:
        char.encode("cp1252")
    except UnicodeEncodeError:
        return False
    return True


@dataclass(frozen=True)
class Text:
    text: str
    bold: bool = False
    color: Color = INK


@dataclass(frozen=True)
class Column:
    title: str
    width: float
    right: bool = False


Cell = str | Text | list[Text]


@dataclass
class _Row:
    cells: list[list[tuple[str, Text]]]
    height: float = field(init=False)
    size: float = 8.5

    def __post_init__(self) -> None:
        lines = max((len(cell) for cell in self.cells), default=1)
        self.height = max(lines, 1) * self.size * _LEADING + 2 * _PAD


class Document:
    def __init__(self) -> None:
        self.replaced = False
        self._pdf = pypdfium2.PdfDocument.new()
        self._fonts = {
            bold: raw.FPDFText_LoadStandardFont(self._pdf.raw, name)
            for bold, name in ((False, b"Helvetica"), (True, b"Helvetica-Bold"))
        }
        self._widths: dict[tuple[str, bool], float] = {}
        self._pages: list[pypdfium2.PdfPage] = []
        self._y = 0.0
        self._new_page()

    # --- what a report is made of ---

    def heading(self, text: str, size: float = 13, *, before: float = 16) -> None:
        self._gap(before)
        self._need(size * _LEADING + 64)  # never alone at the foot of a page
        self.paragraph(text, size=size, bold=True, after=5)

    def paragraph(
        self,
        text: str,
        *,
        size: float = 9.5,
        bold: bool = False,
        color: Color = INK,
        after: float = 4,
    ) -> None:
        for line in self._wrap(text, size, bold, WIDTH):
            self._need(size * _LEADING)
            self._y -= size * _LEADING
            self._draw(line, MARGIN, self._y + size * 0.3, size, bold, color)
        self._gap(after)

    def table(self, columns: list[Column], rows: list[list[Cell]], *, size: float = 8.5) -> None:
        head = self._row(columns, [Text(c.title, True, MUTED) for c in columns], size)
        body = [self._row(columns, row, size) for row in rows]
        self._need(head.height + (body[0].height if body else 0))
        self._put(columns, head, shade=True)
        for row in body:
            if self._y - row.height < _BOTTOM:
                self._new_page()
                self._put(columns, head, shade=True)
            self._put(columns, row)
        self._gap(8)

    def new_page(self) -> None:
        self._new_page()

    # --- drawing ---

    def _new_page(self) -> None:
        self._pages.append(self._pdf.new_page(PAGE_WIDTH, PAGE_HEIGHT))
        self._y = PAGE_HEIGHT - MARGIN

    def _need(self, height: float) -> None:
        if self._y - height < _BOTTOM:
            self._new_page()

    def _gap(self, height: float) -> None:
        # No blank space at the top of a page.
        if self._y < PAGE_HEIGHT - MARGIN:
            self._y -= height

    def _row(self, columns: list[Column], cells: list[Cell], size: float) -> _Row:
        # A row is never split, so one taller than a page is cut to fit it.
        most = int((PAGE_HEIGHT - MARGIN - _BOTTOM - 80) / (size * _LEADING))
        out = []
        for column, cell in zip(columns, cells, strict=True):
            parts = (
                cell if isinstance(cell, list) else [Text(cell) if isinstance(cell, str) else cell]
            )
            lines = [
                (line, part)
                for part in parts
                for line in self._wrap(part.text, size, part.bold, column.width - 2 * _PAD)
            ]
            if len(lines) > most:
                lines = [*lines[: most - 1], ("...", lines[most - 1][1])]
            out.append(lines)
        return _Row(out, size=size)

    def _put(self, columns: list[Column], row: _Row, *, shade: bool = False) -> None:
        width = sum(c.width for c in columns)
        if shade:
            self._box(MARGIN, self._y - row.height, width, row.height, _SHADE)
        left = MARGIN
        for column, lines in zip(columns, row.cells, strict=True):
            y = self._y - _PAD
            for line, part in lines:
                y -= row.size * _LEADING
                x = left + _PAD
                if column.right:
                    x = left + column.width - _PAD - self._width(line, row.size, part.bold)
                self._draw(line, x, y + row.size * 0.34, row.size, part.bold, part.color)
            left += column.width
        self._y -= row.height
        self._box(MARGIN, self._y, width, 0.6, _LINE)

    def _box(self, x: float, y: float, width: float, height: float, color: Color) -> None:
        box = raw.FPDFPageObj_CreateNewRect(x, y, width, height)
        raw.FPDFPageObj_SetFillColor(box, *color, 255)
        raw.FPDFPath_SetDrawMode(box, raw.FPDF_FILLMODE_ALTERNATE, 0)
        raw.FPDFPage_InsertObject(self._pages[-1].raw, box)

    def _draw(
        self, text: str, x: float, y: float, size: float, bold: bool, color: Color, page: int = -1
    ) -> None:
        if not text.strip():
            return
        drawn = raw.FPDFPageObj_CreateTextObj(self._pdf.raw, self._fonts[bold], size)
        data = (text + "\0").encode("utf-16-le")
        raw.FPDFText_SetText(drawn, (ctypes.c_ushort * (len(data) // 2)).from_buffer_copy(data))
        raw.FPDFPageObj_SetFillColor(drawn, *color, 255)
        raw.FPDFPageObj_Transform(drawn, 1, 0, 0, 1, x, y)
        raw.FPDFPage_InsertObject(self._pages[page].raw, drawn)

    # --- text ---

    def _clean(self, text: str) -> str:
        text = unicodedata.normalize("NFC", text).replace("\r\n", "\n").translate(_PLAIN)
        marked = "".join(c if _drawable(c) else "\0" for c in text)
        if "\0" in marked:
            self.replaced = True
            marked = _UNDRAWABLE.sub(UNKNOWN, marked)
        return marked

    def _width(self, text: str, size: float, bold: bool) -> float:
        total = 0.0
        for char in text:
            if (char, bold) not in self._widths:
                found = ctypes.c_float()
                raw.FPDFFont_GetGlyphWidth(self._fonts[bold], ord(char), 1000.0, found)
                self._widths[char, bold] = found.value
            total += self._widths[char, bold]
        return total * size / 1000

    def _wrap(self, text: str, size: float, bold: bool, width: float) -> list[str]:
        lines = []
        for paragraph in self._clean(text).split("\n"):
            line = ""
            for word in paragraph.split():
                joined = f"{line} {word}" if line else word
                if self._width(joined, size, bold) <= width:
                    line = joined
                    continue
                if line:
                    lines.append(line)
                *full, line = self._pieces(word, size, bold, width)
                lines += full
            if line:
                lines.append(line)
        return lines

    def _pieces(self, word: str, size: float, bold: bool, width: float) -> list[str]:
        """A word cut into parts that fit, at a hyphen or slash where there is one."""
        if self._width(word, size, bold) <= width:
            return [word]
        out = [""]
        for part in _BREAK.split(word):
            if out[-1] and self._width(out[-1] + part, size, bold) > width:
                out.append("")
            if self._width(part, size, bold) <= width:
                out[-1] += part
                continue
            for char in part:
                if out[-1] and self._width(out[-1] + char, size, bold) > width:
                    out.append("")
                out[-1] += char
        return out

    def _finish(self, footer: str) -> bytes:
        footer = self._clean(footer)
        for number, page in enumerate(self._pages):
            count = f"Page {number + 1} of {len(self._pages)}"
            self._draw(footer, MARGIN, MARGIN - 14, 8, False, MUTED, number)
            right = PAGE_WIDTH - MARGIN - self._width(count, 8, False)
            self._draw(count, right, MARGIN - 14, 8, False, MUTED, number)
            raw.FPDFPage_GenerateContent(page.raw)
        out = io.BytesIO()
        self._pdf.save(out)
        return out.getvalue()

    def _close(self) -> None:
        for page in self._pages:
            page.close()
        for font in self._fonts.values():
            raw.FPDFFont_Close(font)
        self._pdf.close()


def build(draw: Callable[[Document], None], *, footer: str) -> bytes:
    """The PDF that `draw` writes. Blocking: call it from a thread, not the event loop."""
    with pdfium_lock:
        document = Document()
        try:
            draw(document)
            return document._finish(footer)
        finally:
            document._close()
