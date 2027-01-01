"""Jobs saved while the search still runs, and stopping a search: each job
shows once, the final list goes first, and nothing shown is taken back."""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import UTC, datetime
from uuid import UUID

import httpx
import pytest
from sqlalchemy import select

from app.core import config as research_config
from app.core.errors import AppError
from app.db import pipeline_run as pipeline_run_db
from app.db import pipeline_step as pipeline_step_db
from app.goals import db as goals_db
from app.jobs import match_companies as job
from app.jobs import pipeline_job
from app.models.company import Company
from app.pipelines.job_seeker.services import live_matches
from app.pipelines.state import MatchCandidate
from app.schemas.dossier import CompanyDossier, HomepageResult
from app.services import companies as companies_service
from app.services import matching as matching_service
from tests.helpers import make_user
from tests.test_match_discovery import (
    Discovery,
    _candidate,
    _use,
    sourcing_backends,  # noqa: F401 - a fixture used by name
)

pytestmark = pytest.mark.asyncio


class Arriving(Discovery):
    """Still running for its first reads, one more company proven at each."""

    def __init__(self, partials, final, *, before_read=None, **kwargs):
        super().__init__(final, **kwargs)
        self.partials = list(partials)
        self.before_read = before_read
        self.reads = 0

    def __call__(self, request):
        response = super().__call__(request)
        if request.method == "POST" or self.reads >= len(self.partials):
            return response
        body = {"id": response.json()["id"], "request_id": "", "status": "running"}
        body["partial_candidates"] = self.partials[self.reads]
        self.reads += 1
        return httpx.Response(200, json=body)


ACME = _candidate("acme.example.com", ["Backend Engineer"])
BETA = _candidate("beta.example.com", ["Backend Engineer II"], snippet="Python")
OTHER_ROLE = _candidate("chef.example.com", ["Pastry Chef"])


@pytest.fixture
def own_session(monkeypatch, db_session, sourcing_backends):  # noqa: F811
    @asynccontextmanager
    async def factory():
        yield db_session

    for module in (live_matches, pipeline_job):
        monkeypatch.setattr(module, "async_session_factory", factory)
    # Steps are read in the order they started. The test is one transaction, where
    # the database gives every step the same start, so each gets its real one here.
    start_step = pipeline_step_db.start_step

    async def started_now(db, **kwargs):
        step = await start_step(db, **kwargs)
        step.started_at = datetime.now(UTC)
        await db.commit()
        return step

    monkeypatch.setattr(pipeline_step_db, "start_step", started_now)
    # One research at a time: the test's one session cannot serve two.
    monkeypatch.setattr(research_config.settings, "match_default_company_count", 1)
    return sourcing_backends


async def _start(db_session, email: str):
    owner = await make_user(db_session, email)
    goal = await goals_db.create_goal(
        db_session,
        user_id=owner,
        journey="job_seeker",
        title="Find a role",
        intent={"target_roles": ["Backend Engineer"], "skills": ["Python"]},
    )
    run = await pipeline_run_db.create_pipeline_run(
        db_session, user_id=owner, goal_id=goal.id, kind="company_match"
    )
    return owner, goal.id, run.id


async def _search(run_id, owner, goal_id) -> None:
    await job.match_companies({}, str(run_id), str(owner), str(goal_id))


async def _domains(db_session, owner, ids: list[UUID]) -> list[str]:
    rows = await db_session.execute(
        select(Company.id, Company.domain).where(Company.user_id == owner, Company.id.in_(ids))
    )
    names = {row.id: row.domain for row in rows}
    return [names[i] for i in ids]


def _watch(monkeypatch, db_session, owner, run_id) -> list[tuple[str, int]]:
    """What the page would read after each poll of the search."""
    seen: list[tuple[str, int]] = []
    reader = live_matches.LiveMatches.reader

    def watched(self, **kwargs):
        on_read = reader(self, **kwargs)

        async def read(run):
            await on_read(run)
            view = await matching_service.get_match_run(db_session, user_id=owner, run_id=run_id)
            seen.append((view.stage, len(view.matched_company_ids)))

        return read

    monkeypatch.setattr(live_matches.LiveMatches, "reader", watched)
    return seen


async def test_a_job_shows_while_the_search_still_runs(db_session, monkeypatch, own_session):
    owner, goal_id, run_id = await _start(db_session, "live@match.test")
    _use(monkeypatch, Arriving([[], [OTHER_ROLE], [OTHER_ROLE, ACME]], [ACME, OTHER_ROLE]))
    seen = _watch(monkeypatch, db_session, owner, run_id)

    await _search(run_id, owner, goal_id)

    assert seen == [("searching", 0), ("searching", 0), ("searching", 1), ("searching", 1)]
    done = await matching_service.get_match_run(db_session, user_id=owner, run_id=run_id)
    assert (done.status, done.stage) == ("completed", "done")
    assert await _domains(db_session, owner, done.matched_company_ids) == ["acme.example.com"]
    assert own_session == ["acme.example.com"]


async def test_the_best_goes_first_and_the_one_shown_early_stays(
    db_session, monkeypatch, own_session
):
    owner, goal_id, run_id = await _start(db_session, "best@match.test")
    # Room for one: the first to arrive is not the best of the final list.
    _use(monkeypatch, Arriving([[ACME], [ACME, BETA]], [ACME, BETA]))

    await _search(run_id, owner, goal_id)

    done = await matching_service.get_match_run(db_session, user_id=owner, run_id=run_id)
    domains = await _domains(db_session, owner, done.matched_company_ids)
    assert domains == ["beta.example.com", "acme.example.com"]
    assert own_session == ["beta.example.com"]  # only the final pick is researched


async def test_a_failed_early_save_does_not_fail_the_search(db_session, monkeypatch, own_session):
    owner, goal_id, run_id = await _start(db_session, "broken@match.test")
    _use(monkeypatch, Arriving([[ACME]], [ACME]))

    def broken():
        raise ConnectionError("no connection")

    monkeypatch.setattr(live_matches, "async_session_factory", broken)
    await _search(run_id, owner, goal_id)

    done = await matching_service.get_match_run(db_session, user_id=owner, run_id=run_id)
    assert done.status == "completed" and len(done.matched_company_ids) == 1


async def test_stopping_keeps_what_was_found_and_reads_no_more(
    db_session, monkeypatch, own_session
):
    owner, goal_id, run_id = await _start(db_session, "stop@match.test")
    discovery = Arriving([[ACME]] * 50, [ACME, BETA])
    _use(monkeypatch, discovery)
    reader = live_matches.LiveMatches.reader

    def stops_after_the_first(self, **kwargs):
        on_read = reader(self, **kwargs)

        async def read(run):
            await on_read(run)
            await matching_service.stop_match_run(
                db_session, user_id=owner, run_id=run_id, goal_id=goal_id
            )

        return read

    monkeypatch.setattr(live_matches.LiveMatches, "reader", stops_after_the_first)
    await _search(run_id, owner, goal_id)

    view = await matching_service.get_latest_match_run(db_session, user_id=owner, goal_id=goal_id)
    assert (view.status, view.error_code, view.error) == ("completed", "stopped", None)
    assert await _domains(db_session, owner, view.matched_company_ids) == ["acme.example.com"]
    assert discovery.reads == 2
    assert own_session == []  # nothing is researched for a stopped search


async def test_stopping_during_the_research_reads_no_more_companies(
    db_session, monkeypatch, own_session
):
    owner, goal_id, run_id = await _start(db_session, "late-stop@match.test")
    _use(monkeypatch, Discovery([ACME]))
    save = job.build_company_match_graph.__globals__["save_matches"]

    async def then_stop(state):
        saved = await save(state)
        await matching_service.stop_match_run(
            db_session, user_id=owner, run_id=run_id, goal_id=goal_id
        )
        return saved

    monkeypatch.setitem(job.build_company_match_graph.__globals__, "save_matches", then_stop)
    await _search(run_id, owner, goal_id)

    view = await matching_service.get_match_run(db_session, user_id=owner, run_id=run_id)
    assert view.error_code == "stopped" and len(view.matched_company_ids) == 1
    assert own_session == []


async def test_stopping_an_ended_search_changes_nothing(db_session):
    owner, goal_id, run_id = await _start(db_session, "ended@match.test")
    await pipeline_run_db.claim_run(db_session, run_id=run_id)
    await pipeline_run_db.mark_finished(db_session, run_id=run_id, status="completed")

    view = await matching_service.stop_match_run(
        db_session, user_id=owner, run_id=run_id, goal_id=goal_id
    )
    assert view.error_code is None


async def test_another_person_cannot_stop_it(db_session):
    _, goal_id, run_id = await _start(db_session, "owner@match.test")
    other = await make_user(db_session, "other@match.test")

    with pytest.raises(AppError) as refused:
        await matching_service.stop_match_run(
            db_session, user_id=other, run_id=run_id, goal_id=goal_id
        )
    assert refused.value.status_code == 404


async def test_a_found_company_keeps_its_name_until_its_site_gives_one(db_session):
    owner, goal_id, _ = await _start(db_session, "name@match.test")
    ids = {"user_id": owner, "goal_id": goal_id}

    found = MatchCandidate(domain="acme.example.com", company_name="Acme Ltd")
    saved = await companies_service.save_candidate(db_session, **ids, candidate=found)
    assert saved.homepage_title == "Acme Ltd"

    unnamed = CompanyDossier(domain="acme.example.com")
    read = await companies_service.save_research_result(db_session, **ids, dossier=unnamed)
    assert read.homepage_title == "Acme Ltd"

    site = "https://acme.example.com"
    homepage = HomepageResult(url=site, final_url=site, status_code=200, title="Acme | Payroll")
    named = CompanyDossier(domain="acme.example.com", homepage=homepage)
    await companies_service.save_research_result(db_session, **ids, dossier=named)
    again = await companies_service.save_candidate(db_session, **ids, candidate=found)
    assert again.homepage_title == "Acme | Payroll"
