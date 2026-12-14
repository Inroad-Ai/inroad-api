"""The daily review hand-off: off unless both flags are on; then every user
with an active goal is handed to agents with a short-lived capability, and
one failed hand-off never stops the rest."""

from __future__ import annotations

from app.core.errors import AppError
from app.core.settings import settings
from app.goals import db as goals_db
from app.services import agent_capability, agent_reviews, agents_client
from tests.goal_helpers import goal_for
from tests.helpers import make_user
from tests.test_internal_agents import _Caps


def _record(monkeypatch, fail_for=()):
    calls = []

    async def start_review(*, user_id, capability):
        if user_id in fail_for:
            raise AppError("agents_unavailable", "down", status_code=503)
        calls.append((user_id, capability))

    monkeypatch.setattr(agents_client, "start_review", start_review)
    monkeypatch.setattr(agents_client, "available", lambda: True)
    monkeypatch.setattr(agent_capability, "_override", _Caps())
    return calls


async def test_off_by_default(db_session, monkeypatch):
    calls = _record(monkeypatch)
    monkeypatch.setattr(settings, "agents_daily_review_enabled", False)
    await goal_for(db_session, await make_user(db_session, "off@review.test"))
    assert await agent_reviews.start_daily_reviews(db_session) == 0
    assert calls == []


async def test_every_user_with_an_active_goal_is_handed_off(db_session, monkeypatch):
    monkeypatch.setattr(settings, "agents_daily_review_enabled", True)
    active = await make_user(db_session, "active@review.test")
    await goal_for(db_session, active)
    paused = await make_user(db_session, "paused@review.test")
    goal = await goal_for(db_session, paused)
    await goals_db.update_goal(
        db_session, user_id=paused, goal_id=goal.id, values={"status": "paused"}
    )
    down = await make_user(db_session, "down@review.test")
    await goal_for(db_session, down)
    calls = _record(monkeypatch, fail_for={down})

    assert await agent_reviews.start_daily_reviews(db_session) == 1
    assert [user for user, _ in calls] == [active]
    assert await agent_capability.allows(calls[0][1], active)
