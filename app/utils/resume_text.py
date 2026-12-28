"""Bytes to text, mechanically. No LLM, no network, no state."""

from __future__ import annotations

import io
from collections.abc import Callable, Mapping
from zipfile import BadZipFile

import pdfplumber
from docx import Document
from docx.opc.exceptions import PackageNotFoundError
from lxml.etree import XMLSyntaxError
from pdfplumber.utils.exceptions import PdfminerException

from app.core.errors import AppError
from app.utils.sheets import UnreadableSheet, check_unpacked

PDF_CONTENT_TYPE = "application/pdf"
DOCX_CONTENT_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
TEXT_CONTENT_TYPE = "text/plain"
MARKDOWN_CONTENT_TYPE = "text/markdown"

# A resume is a page or three. Anything past this is not one, and parsing it
# would cost real time and tokens before finding that out.
MAX_RESUME_BYTES = 10 * 1024 * 1024

_FORMAT_LABELS = {
    PDF_CONTENT_TYPE: "PDF",
    DOCX_CONTENT_TYPE: "DOCX",
    TEXT_CONTENT_TYPE: "TXT",
    MARKDOWN_CONTENT_TYPE: "Markdown",
}

# Browsers often send nothing useful for .md and .txt, most often on Windows.
_GENERIC_CONTENT_TYPES = frozenset({"", "application/octet-stream"})
_EXTENSION_CONTENT_TYPES = {
    ".md": MARKDOWN_CONTENT_TYPE,
    ".markdown": MARKDOWN_CONTENT_TYPE,
    ".txt": TEXT_CONTENT_TYPE,
}


def _list_labels(media_types: list[str]) -> str:
    labels = [_FORMAT_LABELS[media_type] for media_type in media_types]
    return ", ".join(labels[:-1]) + f" or {labels[-1]}" if len(labels) > 1 else labels[0]


class UnsupportedResumeType(AppError):
    def __init__(self, content_type: str, accepted: list[str], filename: str | None) -> None:
        extension = filename.rsplit(".", 1)[-1].lower() if filename and "." in filename else ""
        seen = f".{extension} files" if extension else content_type or "a file with no type"
        super().__init__(
            "unsupported_resume_type",
            f"We can't read {seen}. Upload a {_list_labels(accepted)} file.",
            status_code=415,
            details={"content_type": content_type},
        )


class EmptyResumeText(AppError):
    def __init__(self) -> None:
        super().__init__(
            "empty_resume_text",
            "We found no text in that file. It may be a scanned image. Save it "
            "with a text layer, or upload a text version.",
            status_code=422,
        )


class UnreadableResume(AppError):
    def __init__(self) -> None:
        super().__init__(
            "unreadable_resume",
            "That file could not be opened. It may be damaged or password-protected. "
            "Re-save it and upload it again.",
            status_code=422,
        )


class ResumeTooLarge(AppError):
    def __init__(self, size: int, limit: int = MAX_RESUME_BYTES) -> None:
        super().__init__(
            "resume_too_large",
            f"That file is {size // (1024 * 1024)}MB. The limit is "
            f"{limit // (1024 * 1024)}MB. Export it again without "
            "images, or save it as a text file.",
            status_code=413,
            details={"size": size, "limit": limit},
        )


def resolve_media_type(content_type: str, filename: str | None) -> str:
    """Browsers append parameters (`application/pdf; charset=binary`), and the
    bare type is what identifies the format."""
    media_type = content_type.split(";")[0].strip().lower()
    if media_type in _GENERIC_CONTENT_TYPES and filename and "." in filename:
        extension = "." + filename.rsplit(".", 1)[-1].lower()
        return _EXTENSION_CONTENT_TYPES.get(extension, media_type)
    return media_type


def extract_text(
    data: bytes,
    content_type: str,
    formats: Mapping[str, Callable[[bytes], str]] | None = None,
    filename: str | None = None,
    max_bytes: int = MAX_RESUME_BYTES,
) -> str:
    """Raises UnsupportedResumeType, ResumeTooLarge, or EmptyResumeText.
    Never returns an empty string: the caller can't tell that apart from a
    resume that legitimately said nothing."""
    if len(data) > max_bytes:
        raise ResumeTooLarge(len(data), max_bytes)

    formats = formats if formats is not None else RESUME_FORMATS
    media_type = resolve_media_type(content_type, filename)
    reader = formats.get(media_type)
    if reader is None:
        raise UnsupportedResumeType(media_type, list(formats), filename)

    text = reader(data)
    if not text.strip():
        raise EmptyResumeText()
    return text


def _pdf_text(data: bytes) -> str:
    try:
        with pdfplumber.open(io.BytesIO(data)) as pdf:
            pages = [page.extract_text() or "" for page in pdf.pages]
            uris = [link["uri"] for page in pdf.pages for link in page.hyperlinks]
    # pdfplumber wraps every pdfminer failure in this one type.
    except PdfminerException as exc:
        raise UnreadableResume() from exc
    return _with_links("\n".join(pages), uris)


def _docx_text(data: bytes) -> str:
    try:
        check_unpacked(data)
    except UnreadableSheet as exc:
        raise UnreadableResume() from (exc.__cause__ or exc)
    try:
        document = Document(io.BytesIO(data))
    # BadZipFile: not a zip at all (empty, garbage, or password-protected).
    # KeyError: a valid zip missing the OOXML parts a real .docx has.
    # XMLSyntaxError: a valid zip with the right parts, but malformed or
    # truncated XML inside one, e.g. from an interrupted save.
    except (PackageNotFoundError, BadZipFile, KeyError, XMLSyntaxError) as exc:
        raise UnreadableResume() from exc
    # Tables too, not just paragraphs: plenty of resume templates lay the
    # whole document out in a table, and paragraphs alone come back empty.
    cells = [cell.text for table in document.tables for row in table.rows for cell in row.cells]
    paragraphs = list(document.paragraphs) + [
        p
        for table in document.tables
        for row in table.rows
        for cell in row.cells
        for p in cell.paragraphs
    ]
    # paragraph.text skips w:hyperlink runs entirely, so a link whose visible
    # text is "LinkedIn" rather than the URL itself is otherwise lost.
    uris = [link.address for p in paragraphs for link in p.hyperlinks if link.address]
    return _with_links("\n".join([p.text for p in document.paragraphs] + cells), uris)


def _plain_text(data: bytes) -> str:
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise UnreadableResume() from exc
    # NUL bytes mean a binary file renamed to .txt, which decodes without error.
    if "\x00" in text:
        raise UnreadableResume()
    return text


def _with_links(text: str, uris: list[str]) -> str:
    """Append any hyperlink URIs the visible text doesn't already contain.
    A link whose anchor text is a label like "LinkedIn" has no URL in the
    extracted text at all, matching it to a field is left to the LLM."""
    missing = [uri for uri in dict.fromkeys(uris) if uri not in text]
    if not missing:
        return text
    return text + "\n\nLinks found in this document:\n" + "\n".join(missing)


RESUME_FORMATS: Mapping[str, Callable[[bytes], str]] = {
    PDF_CONTENT_TYPE: _pdf_text,
    DOCX_CONTENT_TYPE: _docx_text,
}
DOCUMENT_FORMATS: Mapping[str, Callable[[bytes], str]] = {
    **RESUME_FORMATS,
    TEXT_CONTENT_TYPE: _plain_text,
    MARKDOWN_CONTENT_TYPE: _plain_text,
}
