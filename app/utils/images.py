"""Pictures and scanned pages made small enough for a model to read. Saving them again
also drops what a camera adds, such as where the photo was taken."""

from __future__ import annotations

import io
from threading import Lock

import pypdfium2
from PIL import Image, ImageOps, UnidentifiedImageError

MAX_PIXELS = 50_000_000
MAX_SIDE = 2000
_FORMATS = ("PNG", "JPEG")
# PDFium is not safe to use from two threads at once: everything that uses it takes this.
pdfium_lock = Lock()


class UnreadableImage(Exception):
    """Damaged, not a picture, or too large to open."""


def _jpeg(image: Image.Image) -> bytes:
    image.thumbnail((MAX_SIDE, MAX_SIDE))
    if image.mode != "RGB":
        clear = image.convert("RGBA")
        image = Image.new("RGB", clear.size, "white")
        image.paste(clear, mask=clear.getchannel("A"))
    out = io.BytesIO()
    image.save(out, "JPEG", quality=85)
    return out.getvalue()


def smaller(data: bytes) -> bytes:
    try:
        with Image.open(io.BytesIO(data), formats=_FORMATS) as image:
            if image.width * image.height > MAX_PIXELS:
                raise UnreadableImage
            return _jpeg(ImageOps.exif_transpose(image))
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError) as exc:
        raise UnreadableImage from exc
    except Image.DecompressionBombError as exc:
        raise UnreadableImage from exc


def pdf_pages(data: bytes, limit: int) -> tuple[list[bytes], int]:
    """(the first pages as pictures, how many pages the file has)."""
    with pdfium_lock:
        try:
            pdf = pypdfium2.PdfDocument(data)
        except pypdfium2.PdfiumError as exc:
            raise UnreadableImage from exc
        try:
            pages = []
            for number in range(min(limit, len(pdf))):
                page = pdf[number]
                # Scaled to a fixed size, so a page claiming to be huge costs no more.
                longest = max(*page.get_size(), 1)
                pages.append(_jpeg(page.render(scale=MAX_SIDE / longest).to_pil()))
            return pages, len(pdf)
        except pypdfium2.PdfiumError as exc:
            raise UnreadableImage from exc
        finally:
            pdf.close()


def pdf_page_count(data: bytes) -> int:
    with pdfium_lock:
        try:
            pdf = pypdfium2.PdfDocument(data)
        except pypdfium2.PdfiumError as exc:
            raise UnreadableImage from exc
        try:
            return len(pdf)
        finally:
            pdf.close()
