"""A matched company whose research fails is replaced by the next spare that
also fits, and the run reports the swap."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager

import pytest

from app.core.settings import settings
from app.db import companies as companies_db
from app.db import pipeline_run as pipeline_run_db
from app.pipelines import research_candidate as rc
from app.pipelines.research_pool import ResearchPool
from app.pipelines.state import MatchCandidate
from app.schemas.dossier import CompanyDossier
from app.services import companies as companies_service
from app.services import matching as matching_service
from app.services import sourcing_client as sc
from app.services import sourcing_research as sr
from app.services.sourcing_research import SourcingResearchFailed
from tests.goal_helpers import goal_for, goal_id_for
from tests.helpers import make_user

pytestmark = pytest.mark.asyncio


def _candidate(domain: str) -> MatchCandidate:
    return MatchCandidate(domain=domain, matched_role_title="Backend Engineer", fit_score=71)


@pytest.fixture
def research(monkeypatch, db_session):
    monkeypatch.setattr(settings, "research_backend", "sourcing")

    @asynccontextmanager
    async def same_session():
        yield db_session

    monkeypatch.setattr(rc, "async_session_factory", same_session)
    failing: set[str] = set()

    async def fake_research(domain, **_):
        if domain in failing:
            raise SourcingResearchFailed("deadline_exceeded")
        return CompanyDossier(domain=domain, partial=False, elapsed_ms=1)

    monkeypatch.setattr(rc, "research_via_sourcing", fake_research)
    return failing


async def _start(db_session, domains, *, spares, limit=1):
    user_id = await make_user(db_session, f"swap-{len(domains)}-{len(spares)}@pipeline.test")
    run = await pipeline_run_db.create_pipeline_run(
        db_session,
        user_id=user_id,
        goal_id=(await goal_for(db_session, user_id)).id,
        kind="company_match",
    )
    saved = [
        await companies_service.save_matched_company(
            db_session,
            user_id=user_id,
            domain=d,
            matched_role_title="Backend Engineer",
            matched_role_url=None,
            matched_posted_text=None,
            goal_id=await goal_id_for(db_session, user_id),
        )
        for d in domains
    ]
    pool = ResearchPool(limit=limit, spares=[_candidate(d) for d in spares])
    raws = [
        {
            "provider": None,
            "pipeline_run_id": run.id,
            "user_id": user_id,
            "goal_id": await goal_id_for(db_session, user_id),
            "company_id": company.id,
            "candidate": _candidate(company.domain),
            "pool": pool,
        }
        for company in saved
    ]
    return user_id, run, saved, raws


async def test_a_failed_company_is_replaced_by_the_next_spare(db_session, research):
    research.add("a.com")
    user_id, run, saved, raws = await _start(db_session, ["a.com", "b.com"], spares=["c.com"])
    await matching_service.start_pipeline_step(
        db_session, pipeline_run_id=run.id, step_name="save_matches"
    )

    results = [await rc.research_candidate(raw) for raw in raws]

    domains = await companies_db.list_domains(
        db_session, user_id=user_id, goal_id=await goal_id_for(db_session, user_id)
    )
    assert domains == {"b.com", "c.com"}  # a.com failed and was removed
    rows = await companies_db.list_matched(
        db_session, user_id=user_id, goal_id=await goal_id_for(db_session, user_id)
    )
    # The spare that stepped in keeps what was worked out about it.
    assert 71 in {row.fit_score for row in rows}
    researched = [i for result in results for i in result["researched_company_ids"]]
    assert len(researched) == 2


async def test_the_run_reports_the_swap_as_matched_companies(db_session, research):
    research.add("a.com")
    user_id, run, saved, raws = await _start(db_session, ["a.com", "b.com"], spares=["c.com"])
    step = await matching_service.start_pipeline_step(
        db_session, pipeline_run_id=run.id, step_name="save_matches"
    )
    await matching_service.finish_pipeline_step(
        db_session,
        step_id=step.id,
        status="succeeded",
        output={"saved_company_ids": [str(c.id) for c in saved]},
    )
    for raw in raws:
        await rc.research_candidate(raw)

    result = await matching_service.get_match_run(db_session, user_id=user_id, run_id=run.id)

    by_domain = await companies_db.ids_by_domain(
        db_session, user_id=user_id, goal_id=await goal_id_for(db_session, user_id)
    )
    assert set(result.matched_company_ids) == {by_domain["b.com"][0], by_domain["c.com"][0]}
    assert saved[0].id not in result.matched_company_ids


async def test_without_a_spare_the_failed_company_stays_saved(db_session, research):
    research.add("a.com")
    user_id, _, _, raws = await _start(db_session, ["a.com"], spares=[])

    result = await rc.research_candidate(raws[0])

    assert result["researched_company_ids"] == []
    assert await companies_db.list_domains(
        db_session, user_id=user_id, goal_id=await goal_id_for(db_session, user_id)
    ) == {"a.com"}


async def test_a_spare_that_also_fails_hands_over_to_the_next(db_session, research):
    research.update({"a.com", "c.com"})
    user_id, _, _, raws = await _start(db_session, ["a.com"], spares=["c.com", "d.com"])

    result = await rc.research_candidate(raws[0])

    assert len(result["researched_company_ids"]) == 1
    assert await companies_db.list_domains(
        db_session, user_id=user_id, goal_id=await goal_id_for(db_session, user_id)
    ) == {"d.com"}


async def test_a_company_with_research_is_never_discarded(db_session, research):
    user_id, _, saved, _ = await _start(db_session, ["a.com"], spares=[])
    await companies_service.save_research_result(
        db_session,
        user_id=user_id,
        dossier=CompanyDossier(domain="a.com", partial=False, elapsed_ms=1),
        goal_id=await goal_id_for(db_session, user_id),
    )

    removed = await companies_service.discard_unresearched_match(
        db_session,
        user_id=user_id,
        company_id=saved[0].id,
        goal_id=await goal_id_for(db_session, user_id),
    )

    assert removed is False
    assert await companies_db.list_domains(
        db_session, user_id=user_id, goal_id=await goal_id_for(db_session, user_id)
    ) == {"a.com"}


async def test_the_pool_runs_only_as_many_at_once_as_its_limit():
    pool = ResearchPool(limit=2, spares=[])
    running = peak = 0

    async def work():
        nonlocal running, peak
        async with pool.slot():
            running += 1
            peak = max(peak, running)
            await asyncio.sleep(0.01)
            running -= 1

    await asyncio.gather(*(work() for _ in range(5)))

    assert peak == 2


class _Client:
    def __init__(self, answers):
        self.answers = list(answers)
        self.calls = 0

    async def submit_people(self, domain, request_id):
        self.calls += 1
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


async def test_people_waits_for_a_free_place_when_sourcing_is_busy(monkeypatch):
    monkeypatch.setattr(sr, "PEOPLE_CAPACITY_WAIT_SECONDS", 0)
    busy = sc.SourcingUnavailable(sr.PEOPLE_CAPACITY_CODE)
    client = _Client([busy, busy, "run"])

    assert await sr.submit_people_when_free(client, "a.com", "r", patience=60) == "run"
    assert client.calls == 3


async def test_people_does_not_wait_on_any_other_outage(monkeypatch):
    monkeypatch.setattr(sr, "PEOPLE_CAPACITY_WAIT_SECONDS", 0)
    client = _Client([sc.SourcingUnavailable("http_503"), "run"])

    with pytest.raises(sc.SourcingUnavailable):
        await sr.submit_people_when_free(client, "a.com", "r", patience=60)
    assert client.calls == 1


async def test_people_gives_up_when_its_patience_runs_out(monkeypatch):
    monkeypatch.setattr(sr, "PEOPLE_CAPACITY_WAIT_SECONDS", 1)
    client = _Client([sc.SourcingUnavailable(sr.PEOPLE_CAPACITY_CODE)])

    with pytest.raises(sc.SourcingUnavailable):
        await sr.submit_people_when_free(client, "a.com", "r", patience=0.5)
    assert client.calls == 1
