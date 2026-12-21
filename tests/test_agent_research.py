"""Research a project asked for: every company it names, not just the best
six of a save; each company's research is known as queued, done or failed,
so a project never waits for research that is not coming."""

from __future__ import annotations

from typing import Any

from app.jobs import research_agent_matches as job
from app.schemas.dossier import CompanyDossier
from app.services import agent_research, agent_tools
from app.services import companies as companies_service
from app.services.sourcing_research import SourcingResearchFailed
from tests.goal_helpers import goal_id_for
from tests.test_contacts import _owner
from tests.test_today import _company


class _Redis:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}
        self.jobs: list[tuple] = []

    async def set(self, key: str, value: str, ex: int | None = None) -> None:
        self.values[key] = value

    async def mget(self, keys: list[str]) -> list[str | None]:
        return [self.values.get(k) for k in keys]

    async def enqueue_job(self, name: str, *args: Any, **kwargs: Any) -> None:
        self.jobs.append((name, *args))


async def _bare(db, owner, goal_id, domain: str) -> None:
    await companies_service.save_matched_company(
        db,
        user_id=owner,
        goal_id=goal_id,
        domain=domain,
        matched_role_title=None,
        matched_role_url=None,
        matched_posted_text=None,
        verified_via="agents",
    )


async def test_a_project_gets_research_for_all_its_companies_once(db_session, monkeypatch):
    redis = _Redis()
    monkeypatch.setattr(agent_research, "get_arq_pool", lambda: redis)
    owner = await _owner(db_session, "research-all@agents.test")
    goal_id = await goal_id_for(db_session, owner)
    await _company(db_session, owner, "done.com")
    for domain in ("a.com", "b.com"):
        await _bare(db_session, owner, goal_id, domain)

    queued = await agent_research.request(
        db_session, user_id=owner, goal_id=goal_id, domains=["done.com", "a.com", "b.com", "x.com"]
    )
    again = await agent_research.request(
        db_session, user_id=owner, goal_id=goal_id, domains=["a.com", "b.com"]
    )

    assert queued == ["a.com", "b.com"] and again == []  # researched, unknown and queued skipped
    assert redis.jobs == [("research_agent_matches", str(owner), str(goal_id), ["a.com", "b.com"])]


async def test_research_ends_done_or_failed_and_status_says_which(db_session, monkeypatch):
    redis = _Redis()
    monkeypatch.setattr(agent_research, "get_arq_pool", lambda: redis)
    owner = await _owner(db_session, "research-state@agents.test")
    goal_id = await goal_id_for(db_session, owner)
    for domain in ("ok.com", "bad.com"):
        await _bare(db_session, owner, goal_id, domain)

    async def research(domain):
        if domain == "bad.com":
            raise SourcingResearchFailed("unreadable")
        return CompanyDossier(domain=domain)

    async def save(db, *, user_id, dossier, goal_id):
        return None

    class _Session:
        async def __aenter__(self):
            return None

        async def __aexit__(self, *exc):
            return False

    monkeypatch.setattr(job, "research_via_sourcing", research)
    monkeypatch.setattr(job.companies_service, "save_research_result", save)
    monkeypatch.setattr(job, "async_session_factory", _Session)
    await job.research_agent_matches(
        {"redis": redis}, str(owner), str(goal_id), ["ok.com", "bad.com"]
    )

    rows = await agent_tools.company_status(
        db_session, user_id=owner, goal_id=goal_id, domains=["ok.com", "bad.com"]
    )
    assert {r.domain: r.research for r in rows} == {"ok.com": "done", "bad.com": "failed"}


async def test_research_is_only_for_job_seeker_goals_of_this_user(db_session, monkeypatch):
    import pytest

    from app.core.errors import AppError
    from tests.helpers import make_user

    redis = _Redis()
    monkeypatch.setattr(agent_research, "get_arq_pool", lambda: redis)
    owner = await _owner(db_session, "founder-research@agents.test")
    founder_goal = await goal_id_for(db_session, owner, "founder")
    await _bare(db_session, owner, founder_goal, "clinic.com")

    assert (
        await agent_research.request(
            db_session, user_id=owner, goal_id=founder_goal, domains=["clinic.com"]
        )
        == []
    )
    stranger = await make_user(db_session, "stranger-research@agents.test")
    with pytest.raises(AppError):
        await agent_research.request(
            db_session, user_id=stranger, goal_id=founder_goal, domains=["clinic.com"]
        )
    assert redis.jobs == []
