"""The upload route over HTTP: auth, the multipart shape, and that every file
we cannot read comes back as its own status and code instead of a 500. These
are refused while the file is read, before any database or queue is touched,
so no run needs to exist for them."""

from __future__ import annotations

from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.core.career_arc_limits import MAX_DOCUMENT_BYTES, MAX_DOCUMENT_CHARS
from app.core.rate_limit_policies import CAREER_ARC_PARSE_PER_USER
from app.core.security import create_access_token
from app.main import app
from app.utils.resume_text import DOCX_CONTENT_TYPE, PDF_CONTENT_TYPE
from tests.test_resume_parse import build_docx_with_truncated_xml, build_pdf

PARSE_URL = "/api/career-arc/parse"


def auth_headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {create_access_token(uuid4())}"}


@pytest.fixture
def client():
    with TestClient(app) as test_client:
        yield test_client


def upload(client, data: bytes, content_type: str, filename: str = "arc.bin", headers=None):
    return client.post(
        PARSE_URL,
        files={"file": (filename, data, content_type)},
        headers=headers or auth_headers(),
    )


def test_parse_requires_a_token(client):
    response = client.post(PARSE_URL, files={"file": ("a.txt", b"hello", "text/plain")})

    assert response.status_code == 401


def test_parse_rejects_a_bad_token(client):
    response = upload(client, b"hello", "text/plain", headers={"Authorization": "Bearer nope"})

    assert response.status_code == 401


def test_a_missing_file_is_a_422(client):
    response = client.post(PARSE_URL, headers=auth_headers())

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"


def test_an_unsupported_type_is_a_415_that_names_the_file_type(client):
    response = upload(client, b"PK", "application/vnd.ms-excel", "arc.xlsx")

    error = response.json()["error"]
    assert response.status_code == 415
    assert error["code"] == "unsupported_resume_type"
    assert ".xlsx" in error["message"]
    assert "PDF, DOCX, TXT or Markdown" in error["message"]


def test_a_file_over_the_size_limit_is_a_413_with_a_way_forward(client):
    response = upload(client, b"a" * (MAX_DOCUMENT_BYTES + 1), "text/plain", "arc.txt")

    error = response.json()["error"]
    assert response.status_code == 413
    assert error["code"] == "resume_too_large"
    assert "25MB" in error["message"]
    assert "save it as a text file" in error["message"]


def test_a_corrupt_docx_is_a_422_not_a_500(client):
    for data in (b"not a zip at all", build_docx_with_truncated_xml()):
        response = upload(client, data, DOCX_CONTENT_TYPE, "arc.docx")

        assert response.status_code == 422
        assert response.json()["error"]["code"] == "unreadable_resume"


def test_a_pdf_with_no_text_layer_is_a_422(client):
    response = upload(client, build_pdf([]), PDF_CONTENT_TYPE, "arc.pdf")

    error = response.json()["error"]
    assert response.status_code == 422
    assert error["code"] == "empty_resume_text"
    assert "scanned image" in error["message"]


def test_a_binary_file_renamed_to_txt_is_a_422(client):
    response = upload(client, b"ab\x00cd", "text/plain", "arc.txt")

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "unreadable_resume"


def test_a_document_over_the_character_limit_is_a_422_with_numbers(client):
    response = upload(client, b"a" * (MAX_DOCUMENT_CHARS + 1), "text/plain", "arc.txt")

    error = response.json()["error"]
    assert response.status_code == 422
    assert error["code"] == "career_arc_too_long"
    assert error["details"] == {"length": MAX_DOCUMENT_CHARS + 1, "limit": MAX_DOCUMENT_CHARS}


def test_a_polling_id_that_is_not_an_id_is_a_422(client):
    response = client.get("/api/career-arc/parse/not-a-uuid", headers=auth_headers())

    assert response.status_code == 422


def test_polling_requires_a_token(client):
    assert client.get(f"/api/career-arc/parse/{uuid4()}").status_code == 401


def test_the_parse_route_is_rate_limited_per_user(client):
    headers = auth_headers()

    statuses = [
        upload(client, b"a" * (MAX_DOCUMENT_CHARS + 1), "text/plain", "a.txt", headers).status_code
        for _ in range(CAREER_ARC_PARSE_PER_USER.limit + 1)
    ]

    assert statuses[:-1] == [422] * CAREER_ARC_PARSE_PER_USER.limit
    assert statuses[-1] == 429
