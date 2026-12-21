"""The streamed research endpoint must report real transitions and finish with a saved ID."""

from __future__ import annotations

import json
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.core.settings import settings
from app.routers import companies


@pytest.fixture(autouse=True)
def legacy_backend(monkeypatch):
    """These cover the legacy inline stream, now an explicit opt-in."""
    monkeypatch.setattr(settings, "research_backend", "legacy")


class FakeSession:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return None


async def read_events(response):
    frames = [frame async for frame in response.body_iterator]
    return [
        json.loads(frame.removeprefix("data: ")) for frame in frames if frame.startswith("data: ")
    ]


@pytest.mark.asyncio
async def test_research_stream_reports_progress_then_saved_company(monkeypatch):
    company_id = uuid4()

    async def fake_credentials(_db, *, user_id):
        return {}

    async def fake_research(_domain, *, on_progress, **_kwargs):
        on_progress({"type": "phase", "phase": "gathering"})
        on_progress({"type": "source", "source": "news", "status": "failed"})
        on_progress({"type": "phase", "phase": "creating_brief"})
        return object()

    async def fake_save(_db, *, user_id, goal_id, dossier):
        return SimpleNamespace(id=company_id)

    monkeypatch.setattr(companies, "async_session_factory", FakeSession)
    monkeypatch.setattr(companies.enrichment_service, "resolve_credentials", fake_credentials)
    monkeypatch.setattr(companies, "run_research", fake_research)
    monkeypatch.setattr(companies.companies_service, "save_research_result", fake_save)

    response = await companies.stream_research_domain(
        domain="acme.com", user_id=uuid4(), provider=None
    )
    events = await read_events(response)

    assert response.media_type == "text/event-stream"
    assert events == [
        {"type": "phase", "phase": "verified"},
        {"type": "phase", "phase": "gathering"},
        {"type": "source", "source": "news", "status": "failed"},
        {"type": "phase", "phase": "creating_brief"},
        {"type": "phase", "phase": "saving"},
        {"type": "complete", "company_id": str(company_id)},
    ]


@pytest.mark.asyncio
async def test_research_stream_reports_failure_after_response_starts(monkeypatch):
    async def broken_credentials(_db, *, user_id):
        raise RuntimeError("database unavailable")

    monkeypatch.setattr(companies, "async_session_factory", FakeSession)
    monkeypatch.setattr(companies.enrichment_service, "resolve_credentials", broken_credentials)

    response = await companies.stream_research_domain(
        domain="acme.com", user_id=uuid4(), provider=None
    )
    events = await read_events(response)

    assert events == [
        {"type": "phase", "phase": "verified"},
        {"type": "error", "message": "Research could not complete."},
    ]
