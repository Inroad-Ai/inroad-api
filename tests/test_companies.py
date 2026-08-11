"""Companies list endpoint tests.

Two things worth proving: the route actually enforces auth (no bearer token,
no data), and the query params it accepts turn into the right PostgREST
request (search -> ilike, stage -> eq, sort -> order, page -> Range).
"""

from __future__ import annotations

import httpx
import pytest
from fastapi.testclient import TestClient

from app.core import auth as auth_module
from app.core.config import settings
from app.db import companies as companies_db

# No module-level asyncio mark: this file mixes async tests with sync
# TestClient ones, and pytest.ini's asyncio_mode=auto handles the async ones.


def fake_claims() -> dict:
    return {"sub": "11111111-1111-1111-1111-111111111111", "aud": "authenticated"}


@pytest.fixture(autouse=True)
def bypass_jwt_verification(monkeypatch):
    """No real JWKS network call in tests: any bearer token verifies fine,
    a missing/absent one is rejected by require_bearer_token itself."""
    monkeypatch.setattr(auth_module, "verify_supabase_jwt", lambda token: fake_claims())
    monkeypatch.setattr(settings, "supabase_url", "https://example.supabase.co")
    monkeypatch.setattr(settings, "supabase_anon_key", "test-anon-key")


def company_row(**overrides) -> dict:
    row = {
        "id": "22222222-2222-2222-2222-222222222222",
        "domain": "acme.com",
        "homepage_url": "https://acme.com",
        "homepage_title": "Acme",
        "homepage_description": None,
        "is_hiring": True,
        "open_roles": 3,
        "hiring_source": "greenhouse",
        "careers_url": "https://acme.com/careers",
        "sample_roles": ["Backend Engineer"],
        "stage": "researched",
        "contacted_at": None,
        "notes": None,
        "created_at": "2026-08-01T00:00:00+00:00",
        "updated_at": "2026-08-10T00:00:00+00:00",
    }
    row.update(overrides)
    return row


def mock_transport(rows: list[dict], total: int, capture: dict):
    def handler(request: httpx.Request) -> httpx.Response:
        capture["params"] = dict(request.url.params)
        capture["headers"] = dict(request.headers)
        return httpx.Response(
            200,
            json=rows,
            headers={"content-range": f"0-{max(len(rows) - 1, 0)}/{total}"},
        )

    return httpx.MockTransport(handler)


def patch_httpx_client(monkeypatch, transport: httpx.MockTransport):
    original_init = httpx.AsyncClient.__init__

    def patched_init(self, *args, **kwargs):
        kwargs["transport"] = transport
        original_init(self, *args, **kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "__init__", patched_init)


def test_missing_bearer_token_is_rejected():
    from app.main import app

    with TestClient(app) as client:
        response = client.get("/api/companies")

    assert response.status_code == 401


def test_list_companies_returns_mapped_rows(monkeypatch):
    capture: dict = {}
    patch_httpx_client(monkeypatch, mock_transport([company_row()], total=1, capture=capture))

    from app.main import app

    with TestClient(app) as client:
        response = client.get(
            "/api/companies", headers={"Authorization": "Bearer test-token"}
        )

    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 1
    assert body["items"][0]["domain"] == "acme.com"
    assert body["items"][0]["open_roles"] == 3
    assert capture["headers"]["authorization"] == "Bearer test-token"
    assert capture["headers"]["apikey"]


def test_open_roles_null_is_preserved_not_coerced_to_zero(monkeypatch):
    capture: dict = {}
    row = company_row(is_hiring=None, open_roles=None, hiring_source=None)
    patch_httpx_client(monkeypatch, mock_transport([row], total=1, capture=capture))

    from app.main import app

    with TestClient(app) as client:
        response = client.get(
            "/api/companies", headers={"Authorization": "Bearer test-token"}
        )

    assert response.json()["items"][0]["open_roles"] is None


def test_search_stage_and_sort_build_the_expected_postgrest_query(monkeypatch):
    capture: dict = {}
    patch_httpx_client(monkeypatch, mock_transport([], total=0, capture=capture))

    from app.main import app

    with TestClient(app) as client:
        client.get(
            "/api/companies",
            params={
                "search": "acme",
                "stage": "contacted",
                "sort": "domain_asc",
                "page": 2,
                "page_size": 10,
            },
            headers={"Authorization": "Bearer test-token"},
        )

    assert capture["params"]["domain"] == "ilike.*acme*"
    assert capture["params"]["stage"] == "eq.contacted"
    assert capture["params"]["order"] == "domain.asc"
    assert capture["headers"]["range"] == "10-19"
    # Explicit user_id filter, not just the forwarded token - the service
    # layer scopes queries itself rather than relying solely on RLS.
    assert capture["params"]["user_id"] == "eq.11111111-1111-1111-1111-111111111111"


@pytest.mark.asyncio
async def test_page_past_the_end_is_an_empty_page_not_an_error(monkeypatch):
    """PostgREST answers a page requested past the end of the result set with
    416, not an empty 200. That must surface as an empty page, not a 502."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(416, json={}, headers={"content-range": "*/3"})

    patch_httpx_client(monkeypatch, httpx.MockTransport(handler))

    from app.schemas.company import CompanySort

    rows, total = await companies_db.list_companies(
        token="test-token",
        user_id="11111111-1111-1111-1111-111111111111",
        search=None,
        stage=None,
        sort=CompanySort.updated_desc,
        page=99,
        page_size=25,
    )

    assert rows == []
    assert total == 3


@pytest.mark.asyncio
async def test_db_layer_reports_total_from_content_range(monkeypatch):
    capture: dict = {}
    patch_httpx_client(
        monkeypatch, mock_transport([company_row(), company_row()], total=57, capture=capture)
    )

    from app.schemas.company import CompanySort

    rows, total = await companies_db.list_companies(
        token="test-token",
        user_id="11111111-1111-1111-1111-111111111111",
        search=None,
        stage=None,
        sort=CompanySort.updated_desc,
        page=1,
        page_size=25,
    )

    assert len(rows) == 2
    assert total == 57
