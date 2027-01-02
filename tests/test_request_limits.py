"""The limits that hold for every route: request size, writes per person, and
one log line for each refusal."""

from __future__ import annotations

import io
import logging
import uuid
import zipfile

import pytest
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient

from app.core import rate_limit
from app.core.body_limit import MAX_BODY_BYTES
from app.core.rate_limit_policies import UNPAID_WORK_PER_USER, WRITE_PER_USER
from app.core.security import create_access_token
from app.main import app
from app.utils.resume_text import DOCX_CONTENT_TYPE, UnreadableResume, extract_text

_TOO_LARGE = "That upload is too large. The most we accept is 20 MB."


@pytest.fixture
async def client():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as found:
        yield found


async def test_a_huge_upload_is_refused_even_signed_out(client):
    response = await client.post(
        "/api/ask/files",
        files={"file": ("a.pdf", b"a" * (MAX_BODY_BYTES + 1))},
        headers={"Origin": "http://localhost:3000"},
    )
    assert response.status_code == 413
    error = response.json()["error"]
    assert (error["code"], error["message"]) == ("request_too_large", _TOO_LARGE)
    # The browser can read the answer only with this.
    assert response.headers["access-control-allow-origin"] == "http://localhost:3000"


async def test_a_body_that_declares_no_size_is_counted_as_it_arrives(client):
    async def chunks():
        for _ in range(MAX_BODY_BYTES // (1024 * 1024) + 1):
            yield b"a" * (1024 * 1024)

    response = await client.post(
        "/api/auth/login", content=chunks(), headers={"Content-Type": "application/json"}
    )
    assert response.status_code == 413
    assert response.json()["error"]["code"] == "request_too_large"


async def test_a_body_at_the_limit_gets_through(client):
    response = await client.post(
        "/api/ask/files",
        content=b"a" * MAX_BODY_BYTES,
        headers={"Content-Type": "application/octet-stream"},
    )
    assert response.status_code == 401


def _signed_in() -> dict[str, str]:
    return {"Authorization": f"Bearer {create_access_token(uuid.uuid4())}"}


def test_one_person_cannot_write_without_end(rate_limit_store):
    user = uuid.uuid4()
    headers = {"Authorization": f"Bearer {create_access_token(user)}"}
    key = rate_limit._key(WRITE_PER_USER, str(user))
    rate_limit_store.counts[key], rate_limit_store.ttl[key] = WRITE_PER_USER.limit, 60
    client = TestClient(app, raise_server_exceptions=False)
    refused = client.delete("/api/ask/threads/thread-mine1", headers=headers)
    assert refused.status_code == 429 and refused.json()["error"]["code"] == "rate_limited"
    # Reading is not counted, and another person is not affected.
    assert client.get("/api/ask/threads", headers=headers).status_code != 429
    other = client.delete("/api/ask/threads/thread-mine1", headers=_signed_in())
    assert other.status_code != 429


def test_refreshing_a_session_is_not_limited_by_address(rate_limit_store):
    """The web server refreshes for everyone, so one address is many people."""
    client = TestClient(app, raise_server_exceptions=False)
    client.post("/api/auth/refresh", json={"refresh_token": "nope"})
    assert rate_limit_store.counts == {}


def test_resuming_a_project_spends_the_match_allowance(rate_limit_store):
    user = uuid.uuid4()
    headers = {"Authorization": f"Bearer {create_access_token(user)}"}
    key = rate_limit._key(UNPAID_WORK_PER_USER, str(user))
    rate_limit_store.counts[key], rate_limit_store.ttl[key] = UNPAID_WORK_PER_USER.limit, 60
    client = TestClient(app, raise_server_exceptions=False)
    refused = client.post(f"/api/projects/{uuid.uuid4()}/resume", headers=headers)
    assert refused.status_code == 429


async def test_a_refusal_is_logged_with_its_code_and_no_content(client, caplog):
    with caplog.at_level(logging.INFO, logger="app.main"):
        await client.get("/api/ask/threads")
    [record] = [r for r in caplog.records if r.getMessage() == "request refused"]
    assert record.extra_fields == {
        "code": "missing_token",
        "status_code": 401,
        "path": "/api/ask/threads",
    }


def test_a_word_file_that_unpacks_to_far_too_much_is_refused():
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as packed:
        packed.writestr("word/document.xml", b"0" * (60 * 1024 * 1024))
    with pytest.raises(UnreadableResume):
        extract_text(out.getvalue(), DOCX_CONTENT_TYPE)
