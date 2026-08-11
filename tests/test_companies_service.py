"""Service-layer tests for save-to-pipeline, stage transitions, and the
explicit user_id scoping that backstops RLS.

Three things worth proving here:
1. save_research_result upserts on (user_id, domain) - merge-duplicates,
   not a plain insert that would error or duplicate on a re-research.
2. contacted_at is set on the first transition into 'contacted' only, never
   again after that, regardless of how the stage moves around later.
3. a user can never load another user's company by id, even by guessing a
   valid uuid - the service filters by user_id itself, it doesn't lean on
   RLS alone.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi.testclient import TestClient

from app.core import auth as auth_module
from app.core.config import settings
from app.core.errors import AppError
from app.schemas.company import CompanyStage
from app.schemas.dossier import CompanyDossier, HiringResult, HomepageResult
from app.services import companies as companies_service
from app.services.companies import _should_set_contacted_at, _week_start

USER_ID = "11111111-1111-1111-1111-111111111111"
OTHER_USER_ID = "99999999-9999-9999-9999-999999999999"
COMPANY_ID = "22222222-2222-2222-2222-222222222222"


def fake_claims() -> dict:
    return {"sub": USER_ID, "aud": "authenticated"}


@pytest.fixture(autouse=True)
def bypass_jwt_verification(monkeypatch):
    monkeypatch.setattr(auth_module, "verify_supabase_jwt", lambda token: fake_claims())
    monkeypatch.setattr(settings, "supabase_url", "https://example.supabase.co")
    monkeypatch.setattr(settings, "supabase_anon_key", "test-anon-key")


def patch_httpx_client(monkeypatch, handler):
    transport = httpx.MockTransport(handler)
    original_init = httpx.AsyncClient.__init__

    def patched_init(self, *args, **kwargs):
        kwargs["transport"] = transport
        original_init(self, *args, **kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "__init__", patched_init)


def company_row(**overrides) -> dict:
    row = {
        "id": COMPANY_ID,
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


def dossier() -> CompanyDossier:
    return CompanyDossier(
        domain="acme.com",
        homepage=HomepageResult(
            url="https://acme.com",
            final_url="https://acme.com",
            status_code=200,
            title="Acme",
        ),
        hiring=HiringResult(is_hiring=True, open_roles=3, source="greenhouse"),
        partial=False,
        from_cache=False,
        elapsed_ms=120,
    )


# --------------------------------------------------------------------------
# 1. upsert-on-conflict
# --------------------------------------------------------------------------


async def test_save_research_result_upserts_on_user_and_domain(monkeypatch):
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path == "/rest/v1/companies":
            return httpx.Response(201, json=[company_row()])
        if request.url.path == "/rest/v1/research_runs":
            return httpx.Response(
                201,
                json=[{"id": "33333333-3333-3333-3333-333333333333"}],
            )
        raise AssertionError(f"unexpected path {request.url.path}")

    patch_httpx_client(monkeypatch, handler)

    result = await companies_service.save_research_result(
        token="test-token", user_id=USER_ID, dossier=dossier()
    )

    assert result.domain == "acme.com"

    company_request = next(r for r in requests if r.url.path == "/rest/v1/companies")
    assert company_request.method == "POST"
    assert company_request.url.params["on_conflict"] == "user_id,domain"
    assert "resolution=merge-duplicates" in company_request.headers["prefer"]

    import json

    body = json.loads(company_request.content)
    assert body["user_id"] == USER_ID
    assert body["domain"] == "acme.com"
    # Pipeline state must never be part of a research-driven upsert payload:
    # sending it would silently reset stage on every re-research.
    assert "stage" not in body
    assert "contacted_at" not in body
    assert "notes" not in body

    run_request = next(r for r in requests if r.url.path == "/rest/v1/research_runs")
    run_body = json.loads(run_request.content)
    assert run_body["company_id"] == COMPANY_ID
    assert run_body["user_id"] == USER_ID
    assert run_body["raw_response"]["domain"] == "acme.com"


# --------------------------------------------------------------------------
# 2. first-transition-only contacted_at rule
# --------------------------------------------------------------------------


def test_should_set_contacted_at_only_on_first_transition():
    assert _should_set_contacted_at(None, "contacted") is True
    assert _should_set_contacted_at("2026-08-01T00:00:00+00:00", "contacted") is False
    assert _should_set_contacted_at(None, "responded") is False


async def test_update_stage_sets_contacted_at_once_not_on_later_reentry(monkeypatch):
    patch_bodies: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json=[company_row(stage="researched", contacted_at=None)])
        if request.method == "PATCH":
            import json

            body = json.loads(request.content)
            patch_bodies.append(body)
            return httpx.Response(
                200,
                json=[company_row(stage=body.get("stage", "researched"), contacted_at=body.get("contacted_at"))],
            )
        raise AssertionError("unexpected method")

    patch_httpx_client(monkeypatch, handler)

    result = await companies_service.update_stage(
        token="test-token",
        user_id=USER_ID,
        company_id=COMPANY_ID,
        new_stage=CompanyStage.contacted,
    )

    assert "contacted_at" in patch_bodies[0]
    assert result.contacted_at is not None


async def test_update_stage_does_not_overwrite_existing_contacted_at(monkeypatch):
    patch_bodies: list[dict] = []
    already_contacted_at = "2026-08-01T00:00:00+00:00"

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(
                200,
                json=[company_row(stage="responded", contacted_at=already_contacted_at)],
            )
        if request.method == "PATCH":
            import json

            body = json.loads(request.content)
            patch_bodies.append(body)
            return httpx.Response(
                200,
                json=[company_row(stage=body.get("stage"), contacted_at=already_contacted_at)],
            )
        raise AssertionError("unexpected method")

    patch_httpx_client(monkeypatch, handler)

    # Moving back into 'contacted' a second time must not touch contacted_at.
    await companies_service.update_stage(
        token="test-token",
        user_id=USER_ID,
        company_id=COMPANY_ID,
        new_stage=CompanyStage.contacted,
    )

    assert "contacted_at" not in patch_bodies[0]


# --------------------------------------------------------------------------
# 3. RLS boundary: explicit user_id scoping
# --------------------------------------------------------------------------


async def test_get_company_cannot_load_another_users_company(monkeypatch):
    """The row exists, but for a different user_id. PostgREST (via RLS, and
    now the explicit user_id=eq.<id> filter this layer adds) returns an
    empty result rather than the row - that must surface as 404, not a
    successful fetch of someone else's data."""

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.params["user_id"] == f"eq.{USER_ID}"
        # Simulate the row belonging to OTHER_USER_ID: filtered out entirely.
        return httpx.Response(200, json=[])

    patch_httpx_client(monkeypatch, handler)

    with pytest.raises(AppError) as exc_info:
        await companies_service.get_company(
            token="test-token", user_id=USER_ID, company_id=COMPANY_ID
        )

    assert exc_info.value.status_code == 404


def test_get_company_route_returns_404_for_unowned_company(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=[])

    patch_httpx_client(monkeypatch, handler)

    from app.main import app

    with TestClient(app) as client:
        response = client.get(
            f"/api/companies/{COMPANY_ID}",
            headers={"Authorization": "Bearer test-token"},
        )

    assert response.status_code == 404


# --------------------------------------------------------------------------
# 4. overview aggregation: stage counts, prior-window delta, weekly buckets
# --------------------------------------------------------------------------


def overview_row(**overrides) -> dict:
    row = {"stage": "researched", "contacted_at": None, "created_at": None}
    row.update(overrides)
    return row


async def test_overview_stats_splits_contacted_into_current_and_prior_window(monkeypatch):
    now = datetime.now(timezone.utc)

    def iso(delta_days: float) -> str:
        return (now - timedelta(days=delta_days)).isoformat()

    rows = [
        overview_row(stage="contacted", contacted_at=iso(5)),  # in current window
        overview_row(stage="contacted", contacted_at=iso(20)),  # in prior window
        overview_row(stage="contacted", contacted_at=iso(90)),  # outside both
        overview_row(stage="researched", contacted_at=None),
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=rows)

    patch_httpx_client(monkeypatch, handler)

    stats = await companies_service.get_overview_stats(
        token="test-token", user_id=USER_ID, contacted_window_days=14
    )

    assert stats.total_companies == 4
    assert stats.by_stage["contacted"] == 3
    assert stats.by_stage["researched"] == 1
    assert stats.contacted_within_window == 1
    assert stats.contacted_within_prior_window == 1


async def test_overview_stats_buckets_companies_by_week_created_zero_filled(monkeypatch):
    now = datetime.now(timezone.utc)
    this_week = _week_start(now)

    rows = [
        overview_row(created_at=now.isoformat()),
        overview_row(created_at=now.isoformat()),
        overview_row(created_at=(now - timedelta(weeks=1)).isoformat()),
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=rows)

    patch_httpx_client(monkeypatch, handler)

    stats = await companies_service.get_overview_stats(
        token="test-token", user_id=USER_ID, contacted_window_days=30
    )

    assert len(stats.companies_by_week) == companies_service.WEEKLY_TREND_WEEKS
    assert stats.companies_by_week[-1].week_start == this_week
    assert stats.companies_by_week[-1].count == 2
    assert stats.companies_by_week[-2].count == 1
    # Weeks with nothing created are present with count 0, not omitted -
    # the chart needs continuous x-axis points.
    assert stats.companies_by_week[0].count == 0
