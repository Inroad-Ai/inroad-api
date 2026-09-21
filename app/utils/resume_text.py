"""Bytes to text, mechanically. No LLM, no network, no state."""

from __future__ import annotations

import io
from zipfile import BadZipFile

import pdfplumber
from docx import Document
from docx.opc.exceptions import PackageNotFoundError
from lxml.etree import XMLSyntaxError
from pdfplumber.utils.exceptions import PdfminerException

from app.core.errors import AppError

PDF_CONTENT_TYPE = "application/pdf"
DOCX_CONTENT_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"

# A resume is a page or three. Anything past this is not one, and parsing it
# would cost real time and tokens before finding that out.
MAX_RESUME_BYTES = 10 * 1024 * 1024


class UnsupportedResumeType(AppError):
    def __init__(self, content_type: str) -> None:
        super().__init__(
            "unsupported_resume_type",
            f"Cannot read {content_type or 'a file with no content type'}. Upload a PDF or DOCX.",
            status_code=415,
            details={"content_type": content_type},
        )


class EmptyResumeText(AppError):
    def __init__(self) -> None:
        super().__init__(
            "empty_resume_text",
            "No text could be read from that file. A scanned or image-only "
            "resume has to be re-saved with a text layer.",
            status_code=422,
        )


class UnreadableResume(AppError):
    def __init__(self) -> None:
        super().__init__(
            "unreadable_resume",
            "That file could not be opened. It may be corrupt, or not the "
            "format its name says it is.",
            status_code=422,
        )


class ResumeTooLarge(AppError):
    def __init__(self, size: int) -> None:
        super().__init__(
            "resume_too_large",
            f"That file is {size // (1024 * 1024)}MB. The limit is "
            f"{MAX_RESUME_BYTES // (1024 * 1024)}MB.",
            status_code=413,
            details={"size": size, "limit": MAX_RESUME_BYTES},
        )


def extract_text(data: bytes, content_type: str) -> str:
    """Raises UnsupportedResumeType, ResumeTooLarge, or EmptyResumeText.
    Never returns an empty string: the caller can't tell that apart from a
    resume that legitimately said nothing."""
    if len(data) > MAX_RESUME_BYTES:
        raise ResumeTooLarge(len(data))

    # Browsers append parameters (`application/pdf; charset=binary`), and the
    # bare type is what identifies the format.
    media_type = content_type.split(";")[0].strip().lower()

    if media_type == PDF_CONTENT_TYPE:
        text = _pdf_text(data)
    elif media_type == DOCX_CONTENT_TYPE:
        text = _docx_text(data)
    else:
        raise UnsupportedResumeType(media_type)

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


def _with_links(text: str, uris: list[str]) -> str:
    """Append any hyperlink URIs the visible text doesn't already contain.
    A link whose anchor text is a label like "LinkedIn" has no URL in the
    extracted text at all, matching it to a field is left to the LLM."""
    missing = [uri for uri in dict.fromkeys(uris) if uri not in text]
    if not missing:
        return text
    return text + "\n\nLinks found in this document:\n" + "\n".join(missing)
