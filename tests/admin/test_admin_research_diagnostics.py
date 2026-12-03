from __future__ import annotations

import httpx

from app.services.admin import research_diagnostics
from app.services.admin.research_diagnostics import attach_sourcing_run, from_raw_response

_RAW = {
    "domain": "example.com",
    "research_backend": "sourcing",
    "sourcing_run_id": "a35a9896-c174-4808-94d8-71bb8fd0e279",
    "researched_at": "2026-11-10T07:40:20.581877Z",
    "errors": {
        "people": "people collection failed (SourcingAuthError)",
        "news": "company news collection failed (fetch_blocked)",
    },
    "coverage": {
        "people": {"items": 0, "status": "collection_failed", "reason": "denied"},
        "hiring": {"items": 2, "status": "found", "fresh_until": "2026-11-11T07:40:20Z"},
        "broken": "not a dict",
    },
    "stage_ms": {"research": 2623, "people": 118, "bad": "x"},
    "provider_usage": [
        {"provider": "olostep", "operation": "gap_fill", "requests": 2, "cache_hits": 0},
        {"provider": None},
    ],
    "sources": [{"url": "https://example.com", "page_type": "home"}],
    "homepage": {"body_text": "page text never exposed"},
    "partial_failures": ["extraction timed out"],
}


def test_dossier_errors_name_the_service_component_and_cause():
    diagnostics = from_raw_response(_RAW)

    errors = {error.category: error for error in diagnostics.errors}
    assert errors["people"].service == "inroad-sourcing"
    assert errors["people"].component.startswith("people collector")
    assert errors["people"].error_type == "SourcingAuthError"
    assert "PEOPLE_COLLECT_CALLERS" in (errors["people"].explanation or "")
    assert errors["people"].fix_settings == ["PEOPLE_COLLECT_CALLERS", "PEOPLE_READ_CALLERS"]
    assert errors["news"].error_type == "fetch_blocked"
    assert errors["news"].explanation is None
    assert errors["news"].fix is None
    assert errors["news"].fix_settings == []


def test_dossier_sections_survive_malformed_entries():
    diagnostics = from_raw_response(_RAW)

    assert [item.category for item in diagnostics.coverage] == ["people", "hiring"]
    assert {(t.stage, t.duration_ms) for t in diagnostics.stage_timings} == {
        ("research", 2623),
        ("people", 118),
    }
    assert len(diagnostics.provider_usage) == 1
    assert diagnostics.partial_failures == ["extraction timed out"]
    assert "page text never exposed" not in diagnostics.model_dump_json()
    assert from_raw_response(None).errors == []


async def test_sourcing_run_is_optional_when_sourcing_is_not_configured(monkeypatch):
    monkeypatch.setattr(research_diagnostics.settings, "sourcing_base_url", "")
    diagnostics = from_raw_response(_RAW)

    await attach_sourcing_run(diagnostics)

    assert diagnostics.sourcing_run is None
    assert diagnostics.sourcing_run_unavailable == "admin_peer_not_configured"


async def test_sourcing_run_is_fetched_with_an_admin_read_token(monkeypatch):
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        return httpx.Response(
            200,
            json={
                "id": "a35a9896-c174-4808-94d8-71bb8fd0e279",
                "domain": "example.com",
                "caller_service": "inroad-api",
                "status": "completed",
                "attempt": 1,
                "created_at": "2026-11-10T07:40:18Z",
                "stages": [{"key": "crawl", "label": "Crawl company site", "status": "completed"}],
            },
        )

    async def signer(*, audience: str, scope: str) -> str:
        seen["audience"], seen["scope"] = audience, scope
        return "token"

    original = research_diagnostics.AdminPeerClient

    def client(**kwargs):
        return original(**kwargs, transport=httpx.MockTransport(handler), signer=signer)

    monkeypatch.setattr(research_diagnostics.settings, "sourcing_base_url", "http://sourcing")
    monkeypatch.setattr(research_diagnostics, "AdminPeerClient", client)
    diagnostics = from_raw_response(_RAW)

    await attach_sourcing_run(diagnostics)

    assert seen == {
        "path": "/internal/admin/research-runs/a35a9896-c174-4808-94d8-71bb8fd0e279",
        "audience": "inroad-sourcing",
        "scope": "admin:read",
    }
    assert diagnostics.sourcing_run is not None
    assert diagnostics.sourcing_run.stages[0].key == "crawl"
