"""Resume extraction and parsing.

The fixtures are real files, not fake bytes: python-docx writes the DOCX, and
the PDFs are assembled here from the PDF spec's own object structure. That is
deliberate over pulling in reportlab as a test-only dependency - the builder
below is thirty lines, and building the file by hand is also the only way to
produce the case that matters most, a structurally valid PDF whose pages
carry no text at all, which is what a scanned resume looks like to pdfplumber.

The provider is mocked at the BaseLLMProvider interface, same as the Groq
provider tests mock the Groq client: the boundary, not a socket.
"""

from __future__ import annotations

import io
import zipfile
from zipfile import BadZipFile

import pytest
from docx import Document
from docx.opc.constants import RELATIONSHIP_TYPE
from docx.oxml.ns import qn
from lxml.etree import XMLSyntaxError
from pydantic import BaseModel

from app.core.llm.base import (
    BaseLLMProvider,
    LLMError,
    LLMIncompleteResponseError,
    LLMInvalidResponseError,
    SchemaT,
)
from app.schemas.resume import ResumeParseResult
from app.services.resume_parse import parse_resume
from app.utils.resume_text import (
    DOCX_CONTENT_TYPE,
    MAX_RESUME_BYTES,
    PDF_CONTENT_TYPE,
    EmptyResumeText,
    ResumeTooLarge,
    UnreadableResume,
    UnsupportedResumeType,
    extract_text,
)

# No module-level asyncio mark: this file mixes sync extraction tests with
# async service ones, and pytest.ini's asyncio_mode=auto covers the latter.


# --- fixtures: real files, built in memory ---


def build_pdf(lines: list[str]) -> bytes:
    """A one-page PDF. An empty `lines` gives a valid page with no text
    operators, i.e. what a scanned resume looks like to a text extractor."""
    drawn = "\n".join(f"({line}) Tj 0 -16 Td" for line in lines)
    stream = f"BT /F1 12 Tf 72 720 Td\n{drawn}\nET" if lines else ""

    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        "/Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>",
        f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]

    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n{body}\nendobj\n".encode("latin-1")

    xref_at = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode("latin-1")
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode("latin-1")
    out += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_at}\n%%EOF\n"
    ).encode("latin-1")
    return bytes(out)


def build_docx(lines: list[str]) -> bytes:
    document = Document()
    for line in lines:
        document.add_paragraph(line)
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def build_pdf_with_link(lines: list[str], uri: str, anchor_text: str) -> bytes:
    """A one-page PDF like build_pdf, plus a link annotation whose visible
    text is `anchor_text` rather than the URI itself, the "LinkedIn" case."""
    drawn = "\n".join(f"({line}) Tj 0 -16 Td" for line in [*lines, anchor_text])
    stream = f"BT /F1 12 Tf 72 720 Td\n{drawn}\nET"

    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        "/Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R /Annots [6 0 R] >>",
        f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        f"<< /Type /Annot /Subtype /Link /Rect [72 700 200 720] /A << /S /URI /URI ({uri}) >> >>",
    ]

    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n{body}\nendobj\n".encode("latin-1")

    xref_at = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode("latin-1")
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode("latin-1")
    out += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_at}\n%%EOF\n"
    ).encode("latin-1")
    return bytes(out)


def build_docx_with_hyperlink(lines: list[str], uri: str, anchor_text: str) -> bytes:
    """A DOCX like build_docx, plus one paragraph whose only text is a
    hyperlink run, the case paragraph.text silently drops."""
    document = Document()
    for line in lines:
        document.add_paragraph(line)

    paragraph = document.add_paragraph()
    r_id = paragraph.part.relate_to(uri, RELATIONSHIP_TYPE.HYPERLINK, is_external=True)
    hyperlink = paragraph._p.makeelement(qn("w:hyperlink"), {qn("r:id"): r_id})
    run = paragraph.add_run(anchor_text)
    run._r.getparent().remove(run._r)
    hyperlink.append(run._r)
    paragraph._p.append(hyperlink)

    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def build_non_docx_zip() -> bytes:
    """A valid zip with none of the OOXML parts a real .docx has, the shape
    of some other file simply renamed to .docx."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        zf.writestr("hello.txt", "not a docx package")
    return buffer.getvalue()


def build_docx_with_truncated_xml() -> bytes:
    """A real .docx, zip container and OOXML parts intact, but
    word/document.xml cut off mid-tag, the shape of an interrupted save."""
    document = Document()
    document.add_paragraph("Ada Lovelace")
    buffer = io.BytesIO()
    document.save(buffer)

    out = io.BytesIO()
    with (
        zipfile.ZipFile(buffer, "r") as src,
        zipfile.ZipFile(out, "w") as dst,
    ):
        for item in src.infolist():
            data = src.read(item.filename)
            if item.filename == "word/document.xml":
                data = data[: len(data) // 2]
            dst.writestr(item, data)
    return out.getvalue()


RESUME_LINES = [
    "Ada Lovelace",
    "ada@example.com",
    "Berlin, Germany",
    "Backend engineer, 9 years",
]

# Long enough to clear the service's minimum for the empty-extraction check.
LONG_RESUME_LINES = RESUME_LINES + [
    "Senior Backend Engineer, Analytical Engines Ltd, 2019 to present",
    "Built the note-taking pipeline that turned mechanical notation into output",
    "Python, PostgreSQL, Redis, FastAPI, SQLAlchemy, Docker, Kubernetes",
    "Previously: Staff Engineer, Difference Engine Co, 2015 to 2019",
]

PARSED = ResumeParseResult(
    full_name="Ada Lovelace",
    email="ada@example.com",
    location="Berlin, Germany",
    skills=["Python", "PostgreSQL"],
)


class FakeProvider(BaseLLMProvider):
    def __init__(self, result: BaseModel | Exception) -> None:
        self._result = result
        self.prompts: list[str] = []

    async def generate_structured(self, prompt: str, schema: type[SchemaT]) -> SchemaT:
        self.prompts.append(prompt)
        if isinstance(self._result, Exception):
            raise self._result
        return self._result


# --- extraction ---


def test_pdf_text_is_extracted():
    text = extract_text(build_pdf(RESUME_LINES), PDF_CONTENT_TYPE)

    assert "Ada Lovelace" in text
    assert "ada@example.com" in text


def test_docx_text_is_extracted():
    text = extract_text(build_docx(RESUME_LINES), DOCX_CONTENT_TYPE)

    assert "Ada Lovelace" in text
    assert "Backend engineer, 9 years" in text


def test_pdf_hyperlink_uri_is_appended_when_anchor_text_hides_it():
    data = build_pdf_with_link(RESUME_LINES, "https://linkedin.com/in/ada", "LinkedIn")

    text = extract_text(data, PDF_CONTENT_TYPE)

    assert "LinkedIn" in text
    assert "https://linkedin.com/in/ada" in text


def test_docx_hyperlink_uri_is_appended_when_anchor_text_hides_it():
    data = build_docx_with_hyperlink(RESUME_LINES, "https://linkedin.com/in/ada", "LinkedIn")

    text = extract_text(data, DOCX_CONTENT_TYPE)

    assert "LinkedIn" in text
    assert "https://linkedin.com/in/ada" in text


def test_link_already_visible_in_text_is_not_duplicated():
    uri = "https://linkedin.com/in/ada"
    data = build_pdf_with_link([*RESUME_LINES, uri], uri, "")

    text = extract_text(data, PDF_CONTENT_TYPE)

    assert text.count(uri) == 1


def test_content_type_parameters_are_ignored():
    text = extract_text(build_pdf(RESUME_LINES), "application/pdf; charset=binary")

    assert "Ada Lovelace" in text


def test_unsupported_type_is_rejected():
    with pytest.raises(UnsupportedResumeType) as exc_info:
        extract_text(b"plain text resume", "text/plain")

    assert exc_info.value.code == "unsupported_resume_type"
    assert exc_info.value.details["content_type"] == "text/plain"


def test_pdf_with_no_text_layer_is_rejected():
    with pytest.raises(EmptyResumeText) as exc_info:
        extract_text(build_pdf([]), PDF_CONTENT_TYPE)

    assert exc_info.value.code == "empty_resume_text"


def test_corrupt_file_is_rejected():
    with pytest.raises(UnreadableResume):
        extract_text(b"not a pdf at all", PDF_CONTENT_TYPE)


def test_corrupt_docx_is_rejected():
    """Garbage bytes aren't a zip at all, the same shape a password-protected
    .docx has from the outside, Office wraps it in a different container."""
    with pytest.raises(UnreadableResume) as exc_info:
        extract_text(b"not a docx at all", DOCX_CONTENT_TYPE)
    assert isinstance(exc_info.value.__cause__, BadZipFile)


def test_a_valid_zip_that_is_not_a_docx_is_rejected():
    with pytest.raises(UnreadableResume) as exc_info:
        extract_text(build_non_docx_zip(), DOCX_CONTENT_TYPE)
    assert isinstance(exc_info.value.__cause__, KeyError)


def test_a_docx_with_truncated_xml_is_rejected():
    """Zip container and part names intact, but the XML inside one part is
    cut off, the shape of an interrupted save."""
    with pytest.raises(UnreadableResume) as exc_info:
        extract_text(build_docx_with_truncated_xml(), DOCX_CONTENT_TYPE)
    assert isinstance(exc_info.value.__cause__, XMLSyntaxError)


def test_oversized_file_is_rejected():
    with pytest.raises(ResumeTooLarge):
        extract_text(b"x" * (MAX_RESUME_BYTES + 1), PDF_CONTENT_TYPE)


# --- the service ---


async def test_parse_returns_the_validated_result():
    provider = FakeProvider(PARSED)

    result = await parse_resume(
        data=build_pdf(RESUME_LINES), content_type=PDF_CONTENT_TYPE, provider=provider
    )

    assert result == PARSED
    assert "Ada Lovelace" in provider.prompts[0]


async def test_parse_reads_docx_too():
    provider = FakeProvider(PARSED)

    result = await parse_resume(
        data=build_docx(RESUME_LINES), content_type=DOCX_CONTENT_TYPE, provider=provider
    )

    assert result.full_name == "Ada Lovelace"


async def test_parse_rejects_an_unsupported_type_before_calling_the_model():
    provider = FakeProvider(PARSED)

    with pytest.raises(UnsupportedResumeType):
        await parse_resume(data=b"resume", content_type="text/plain", provider=provider)

    assert provider.prompts == []


async def test_parse_rejects_empty_text_before_calling_the_model():
    provider = FakeProvider(PARSED)

    with pytest.raises(EmptyResumeText):
        await parse_resume(data=build_pdf([]), content_type=PDF_CONTENT_TYPE, provider=provider)

    assert provider.prompts == []


async def test_parse_propagates_a_provider_failure():
    provider = FakeProvider(LLMError("Model did not return valid output"))

    with pytest.raises(LLMError):
        await parse_resume(
            data=build_pdf(RESUME_LINES),
            content_type=PDF_CONTENT_TYPE,
            provider=provider,
        )


async def test_a_resume_missing_everything_optional_still_parses():
    provider = FakeProvider(ResumeParseResult())

    result = await parse_resume(
        data=build_pdf(RESUME_LINES), content_type=PDF_CONTENT_TYPE, provider=provider
    )

    assert result.full_name is None
    assert result.skills == []
    assert result.work_history == []


async def test_a_resume_with_no_education_still_parses():
    """The completeness check is not allowed to require a section. Plenty of
    resumes list none."""
    provider = FakeProvider(
        ResumeParseResult(full_name="Ada Lovelace", skills=["Python"], education=[])
    )

    result = await parse_resume(
        data=build_pdf(LONG_RESUME_LINES), content_type=PDF_CONTENT_TYPE, provider=provider
    )

    assert result.education == []


async def test_an_empty_extraction_from_a_full_resume_fails():
    provider = FakeProvider(ResumeParseResult())

    with pytest.raises(LLMInvalidResponseError):
        await parse_resume(
            data=build_pdf(LONG_RESUME_LINES),
            content_type=PDF_CONTENT_TYPE,
            provider=provider,
        )


async def test_a_truncation_never_reaches_the_caller():
    """The provider raises before the service sees anything, so nothing
    partial is ever returned for persistence."""
    provider = FakeProvider(LLMIncompleteResponseError("hit the output limit"))

    with pytest.raises(LLMIncompleteResponseError):
        await parse_resume(
            data=build_pdf(RESUME_LINES), content_type=PDF_CONTENT_TYPE, provider=provider
        )
