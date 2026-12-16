"""Agent matches are researched by one job, a few at a time like the fixed
match pipeline, so sourcing's status quota holds; one failed domain never
stops the rest."""

from __future__ import annotations

import asyncio

from app.jobs import research_agent_matches as job
from app.schemas.dossier import CompanyDossier
from app.services.sourcing_research import SourcingResearchFailed


async def test_each_domain_is_researched_and_saved_two_at_a_time(monkeypatch):
    running, peak, saved = 0, 0, []

    async def research(domain):
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        await asyncio.sleep(0.01)
        running -= 1
        if domain == "bad.example":
            raise SourcingResearchFailed("unreadable")
        return CompanyDossier(domain=domain)

    async def save(db, *, user_id, dossier, goal_id):
        saved.append(dossier.domain)

    class _Session:
        async def __aenter__(self):
            return None

        async def __aexit__(self, *exc):
            return False

    monkeypatch.setattr(job, "research_via_sourcing", research)
    monkeypatch.setattr(job.companies_service, "save_research_result", save)
    monkeypatch.setattr(job, "async_session_factory", _Session)
    monkeypatch.setattr(job.settings, "match_research_concurrency", 2)
    domains = ["a.example", "bad.example", "c.example", "d.example"]

    done = await job.research_agent_matches(
        {}, "00000000-0000-0000-0000-000000000001", "00000000-0000-0000-0000-000000000002", domains
    )

    assert sorted(saved) == ["a.example", "c.example", "d.example"] and done == 3
    assert peak == 2
