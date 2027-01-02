"""The tools behind "who should I reach out to at X, and how?": research one
company (any goal of the person's), follow that research, read what it found
(with sources) and who to contact, and keep a written message as a draft in
Review. Never another person's goal or person; nothing is sent."""

from __future__ import annotations

from typing import Any

import pytest

from app.core.errors import AppError
from app.db import outreach as outreach_db
from app.services import agent_reach_out, today
from tests.goal_helpers import goal_for, goal_id_for
from tests.test_contacts import _owner
from tests.test_today import _company


class _Redis:
    def __init__(self) -> None:
        self.hashes: dict[str, dict[str, str]] = {}
        self.lists: dict[str, list[str]] = {}
        self.jobs: list[tuple] = []

    async def exists(self, *keys):
        return 0

    async def enqueue_job(self, name: str, *args: Any, **kwargs: Any) -> object:
        self.jobs.append((name, *args))
        return object()

    async def hset(self, key: str, mapping: dict[str, str]) -> None:
        self.hashes.setdefault(key, {}).update(mapping)

    async def hgetall(self, key: str) -> dict[str, str]:
        return self.hashes.get(key, {})

    async def expire(self, key: str, seconds: int) -> None:
        return None

    async def delete(self, key: str) -> None:
        self.hashes.pop(key, None)

    async def lrange(self, key: str, start: int, end: int) -> list[str]:
        return self.lists.get(key, [])


async def test_research_starts_for_any_of_the_persons_goals(db_session, monkeypatch):
    redis = _Redis()
    monkeypatch.setattr(agent_reach_out, "get_arq_pool", lambda: redis)
    owner = await _owner(db_session, "reach-research@agents.test")
    founder = await goal_for(db_session, owner, "founder")

    started = await agent_reach_out.start_research(
        db_session, user_id=owner, goal_id=founder.id, domain="https://4Impact.vc/team"
    )
    status = await agent_reach_out.research_status(
        db_session, user_id=owner, goal_id=founder.id, domain="4impact.vc"
    )

    assert started.domain == "4impact.vc" and status.status == "queued"
    assert redis.jobs[0][0] == "complete_company_research"


async def test_the_brief_has_sources_and_who_to_contact(db_session):
    owner = await _owner(db_session, "reach-brief@agents.test")
    goal_id = await goal_id_for(db_session, owner)
    await _company(db_session, owner, "brief.com")

    brief = await agent_reach_out.brief(
        db_session, user_id=owner, goal_id=goal_id, domain="brief.com"
    )

    assert brief.domain == "brief.com" and brief.researched
    assert brief.people and brief.people[0].name == "Founder of brief.com"
    assert brief.people[0].pick_rank == 1 and brief.people[0].why


async def test_a_written_message_is_kept_as_a_draft_never_sent(db_session):
    owner = await _owner(db_session, "reach-draft@agents.test")
    goal_id = await goal_id_for(db_session, owner)
    await _company(db_session, owner, "draft.com")
    queue = await today.queue(db_session, user_id=owner, goal_id=goal_id)
    person = next(i for i in queue.items if i.domain == "draft.com").contact.person_id

    await agent_reach_out.save_draft(
        db_session,
        user_id=owner,
        goal_id=goal_id,
        person_id=person,
        subject="Quick question",
        body="Hi, I read about your work on X.",
    )

    drafts = await outreach_db.list_drafts(
        db_session, user_id=owner, person_id=person, goal_id=goal_id
    )
    assert [(d.subject, d.sent_at) for d in drafts] == [("Quick question", None)]


async def test_nobody_else_s_goal_or_person(db_session, monkeypatch):
    monkeypatch.setattr(agent_reach_out, "get_arq_pool", lambda: _Redis())
    owner = await _owner(db_session, "reach-owner@agents.test")
    other = await _owner(db_session, "reach-other@agents.test")
    goal_id = await goal_id_for(db_session, owner)
    await _company(db_session, owner, "mine.com")
    queue = await today.queue(db_session, user_id=owner, goal_id=goal_id)
    person = next(i for i in queue.items if i.domain == "mine.com").contact.person_id

    with pytest.raises(AppError):
        await agent_reach_out.start_research(
            db_session, user_id=other, goal_id=goal_id, domain="x.com"
        )
    with pytest.raises(AppError):
        await agent_reach_out.save_draft(
            db_session,
            user_id=other,
            goal_id=await goal_id_for(db_session, other),
            person_id=person,
            subject="s",
            body="b",
        )


async def test_the_routes_need_a_capability_for_that_user(db_session):
    from httpx import ASGITransport, AsyncClient

    from app.core.inbound_auth.service_auth import get_service_auth
    from app.core.inbound_auth.service_auth_keys import build_binding
    from app.core.settings import settings
    from app.db.session import get_db
    from app.main import app
    from app.services import agent_capability
    from tests.agents_tokens import AGENTS, bearer, trusted
    from tests.test_internal_agents import _Caps

    owner = await _owner(db_session, "reach-route@agents.test")
    other = await _owner(db_session, "reach-route-other@agents.test")
    goal_id = await goal_id_for(db_session, owner)
    agent_capability._override = _Caps()
    app.dependency_overrides[get_db] = lambda: db_session
    app.dependency_overrides[get_service_auth] = lambda: build_binding(trusted(AGENTS.entry()))
    old_callers = settings.agents_callers
    settings.agents_callers = ["inroad-agents"]
    try:
        cap_other = {"X-Inroad-Capability": await agent_capability.mint(other, ttl_seconds=60)}
        cap_owner = {"X-Inroad-Capability": await agent_capability.mint(owner, ttl_seconds=60)}
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test", headers=bearer()
        ) as c:
            url = f"/internal/v1/users/{owner}/goals/{goal_id}/companies/brief"
            refused = await c.get(url, params={"domain": "x.com"}, headers=cap_other)
            allowed = await c.get(url, params={"domain": "x.com"}, headers=cap_owner)
    finally:
        app.dependency_overrides.clear()
        agent_capability._override = None
        settings.agents_callers = old_callers

    assert refused.status_code == 403
    assert allowed.status_code == 200 and allowed.json()["researched"] is False
