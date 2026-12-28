"""The parse route, over HTTP.

TestClient rather than a direct service call, because what's under test here
is the route: auth, the multipart shape, and that the typed extraction errors
come back as their own status codes instead of a 500. The provider is
overridden through FastAPI's dependency system so nothing reaches Groq.
"""

from __future__ import annotations

from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.core.llm.base import LLMError
from app.core.llm.provider import get_resume_parse_llm_provider
from app.core.security import create_access_token
from app.main import app
from app.schemas.resume import ResumeParseResult
from app.utils.resume_text import DOCX_CONTENT_TYPE, MAX_RESUME_BYTES, PDF_CONTENT_TYPE
from tests.test_resume_parse import (
    PARSED,
    RESUME_LINES,
    FakeProvider,
    build_docx,
    build_docx_with_truncated_xml,
    build_pdf,
)

PARSE_URL = "/api/resume/parse"


def auth_headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {create_access_token(uuid4())}"}


@pytest.fixture
def client(request):
    """Overrides the provider dependency for the duration of one test. The
    marker carries what the fake should return, so a test that wants a
    failing provider doesn't need its own fixture."""
    result = getattr(request, "param", PARSED)
    app.dependency_overrides[get_resume_parse_llm_provider] = lambda: FakeProvider(result)
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


def upload(client: TestClient, data: bytes, content_type: str, **kwargs):
    return client.post(
        PARSE_URL,
        files={"file": ("resume.bin", data, content_type)},
        headers=auth_headers(),
        **kwargs,
    )


def test_parse_returns_the_parsed_resume(client):
    response = upload(client, build_pdf(RESUME_LINES), PDF_CONTENT_TYPE)

    assert response.status_code == 200
    assert response.json() == PARSED.model_dump()


def test_parse_accepts_docx(client):
    response = upload(client, build_docx(RESUME_LINES), DOCX_CONTENT_TYPE)

    assert response.status_code == 200
    assert response.json()["full_name"] == "Ada Lovelace"


def test_parse_requires_a_token(client):
    response = client.post(
        PARSE_URL, files={"file": ("resume.pdf", build_pdf(RESUME_LINES), PDF_CONTENT_TYPE)}
    )

    assert response.status_code == 401


def test_parse_rejects_a_bad_token(client):
    response = client.post(
        PARSE_URL,
        files={"file": ("resume.pdf", build_pdf(RESUME_LINES), PDF_CONTENT_TYPE)},
        headers={"Authorization": "Bearer nonsense"},
    )

    assert response.status_code == 401


def test_unsupported_type_is_a_415_not_a_500(client):
    response = upload(client, b"a plain text resume", "text/plain")

    assert response.status_code == 415
    assert response.json()["error"]["code"] == "unsupported_resume_type"


def test_an_oversized_file_is_a_413(client):
    # Well over, so a message built from the bytes read would show the wrong size.
    response = upload(client, b"x" * (MAX_RESUME_BYTES + 5 * 1024 * 1024), PDF_CONTENT_TYPE)

    assert response.status_code == 413
    error = response.json()["error"]
    assert error["code"] == "resume_too_large"
    assert error["message"].startswith("That file is over the 10MB limit.")


def test_unreadable_content_is_a_422(client):
    response = upload(client, b"this is not a pdf", PDF_CONTENT_TYPE)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "unreadable_resume"


def test_unreadable_docx_content_is_a_422_not_a_500(client):
    response = upload(client, b"this is not a docx", DOCX_CONTENT_TYPE)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "unreadable_resume"


def test_docx_with_truncated_xml_is_a_422_not_a_500(client):
    response = upload(client, build_docx_with_truncated_xml(), DOCX_CONTENT_TYPE)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "unreadable_resume"


def test_a_pdf_with_no_text_layer_is_a_422(client):
    response = upload(client, build_pdf([]), PDF_CONTENT_TYPE)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "empty_resume_text"


@pytest.mark.parametrize("client", [LLMError("Model did not return valid output")], indirect=True)
def test_a_provider_failure_is_a_502(client):
    response = upload(client, build_pdf(RESUME_LINES), PDF_CONTENT_TYPE)

    assert response.status_code == 502
    assert response.json()["error"]["code"] == "llm_failed"


def test_a_missing_file_is_a_422(client):
    response = client.post(PARSE_URL, headers=auth_headers())

    assert response.status_code == 422


@pytest.mark.parametrize("client", [ResumeParseResult()], indirect=True)
def test_an_all_empty_parse_still_returns_200(client):
    response = upload(client, build_pdf(RESUME_LINES), PDF_CONTENT_TYPE)

    assert response.status_code == 200
    assert response.json()["skills"] == []
    assert response.json()["full_name"] is None
