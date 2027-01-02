"""The daily review hand-off: off unless both flags are on; then every user who
has an active goal, signed in within two weeks and has not turned the review
off is handed to agents, a capped number per run and spread over time, with a
short-lived capability each. One failed hand-off never stops the rest."""

from __future__ import annotations

from app.core.errors import AppError
from app.core.settings import settings
from app.goals import db as goals_db
from app.services import agent_capability, agent_reviews, agents_client
from app.services import settings as settings_service
from tests.goal_helpers import goal_for
from tests.helpers import give_credits, make_user
from tests.test_internal_agents import _Caps


def _record(monkeypatch, fail_for=()):
    calls = []

    async def start_review(*, user_id, capability, delay_seconds=0):
        if user_id in fail_for:
            raise AppError("agents_unavailable", "down", status_code=503)
        calls.append((user_id, capability, delay_seconds))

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


async def _opt_in(db, user_id):
    """Signed in lately: what makes a person eligible; the review is on by default."""
    from datetime import UTC, datetime, timedelta

    from app.models.refresh_token import RefreshToken

    db.add(
        RefreshToken(
            user_id=user_id,
            token_hash=f"hash-{user_id}",
            expires_at=datetime.now(UTC) + timedelta(days=30),
        )
    )
    await db.flush()


async def test_active_users_get_it_unless_they_turned_it_off(db_session, monkeypatch):
    monkeypatch.setattr(settings, "agents_daily_review_enabled", True)
    active = await make_user(db_session, "active@review.test")
    await goal_for(db_session, active)
    await _opt_in(db_session, active)
    away = await make_user(db_session, "away@review.test")  # never signed in lately
    await goal_for(db_session, away)
    off = await make_user(db_session, "off-switch@review.test")
    await goal_for(db_session, off)
    await _opt_in(db_session, off)
    await settings_service.update_settings(db_session, user_id=off, daily_review_enabled=False)
    paused = await make_user(db_session, "paused@review.test")
    goal = await goal_for(db_session, paused)
    await _opt_in(db_session, paused)
    await goals_db.update_goal(
        db_session, user_id=paused, goal_id=goal.id, values={"status": "paused"}
    )
    down = await make_user(db_session, "down@review.test")
    await goal_for(db_session, down)
    await _opt_in(db_session, down)
    calls = _record(monkeypatch, fail_for={down})

    assert await agent_reviews.start_daily_reviews(db_session) == 1
    assert [user for user, _, _ in calls] == [active]
    assert await agent_capability.allows(calls[0][1], active)


async def test_a_run_is_capped_and_spread_over_the_window(db_session, monkeypatch):
    monkeypatch.setattr(settings, "agents_daily_review_enabled", True)
    monkeypatch.setattr(settings, "agents_daily_review_max_users", 3)
    monkeypatch.setattr(settings, "agents_daily_review_spread_seconds", 1800)
    for i in range(5):
        user = await make_user(db_session, f"many{i}@review.test")
        await goal_for(db_session, user)
        await _opt_in(db_session, user)
    calls = _record(monkeypatch)

    assert await agent_reviews.start_daily_reviews(db_session) == 3
    delays = sorted(d for _, _, d in calls)
    assert delays[0] == 0 and delays[-1] < 1800 and len(set(delays)) == 3


async def test_one_user_can_be_reviewed_by_hand_without_the_others(db_session, monkeypatch):
    monkeypatch.setattr(settings, "agents_daily_review_enabled", True)
    me = await make_user(db_session, "me@review.test")
    other = await make_user(db_session, "other@review.test")
    for user in (me, other):
        await goal_for(db_session, user)
        await _opt_in(db_session, user)
    calls = _record(monkeypatch)

    await agent_reviews.start_review_for(db_session, user_id=me)

    assert [user for user, _, _ in calls] == [me]


async def test_capabilities_outlive_an_agents_run_and_its_start_delay(db_session, monkeypatch):
    _record(monkeypatch)
    lifetimes: list[int] = []

    async def mint(user_id, *, ttl_seconds):
        lifetimes.append(ttl_seconds)
        return "cap"

    monkeypatch.setattr(agent_capability, "mint", mint)
    me = await make_user(db_session, "ttl@review.test")

    await agent_reviews.start_review_for(db_session, user_id=me, delay_seconds=1200)

    # inroad-agents lets one plan run for 25 minutes.
    assert lifetimes == [1200 + agent_capability.AGENT_RUN_TTL_SECONDS]
    assert agent_capability.AGENT_RUN_TTL_SECONDS > 25 * 60


async def test_with_billing_on_free_people_get_no_review(db_session, monkeypatch):
    monkeypatch.setattr(settings, "agents_daily_review_enabled", True)
    monkeypatch.setattr(settings, "billing_enabled", True)
    calls = _record(monkeypatch)
    user = await make_user(db_session, "free@review.test")
    await goal_for(db_session, user)
    await _opt_in(db_session, user)
    assert await agent_reviews.start_daily_reviews(db_session) == 0

    await give_credits(db_session, user)
    assert await agent_reviews.start_daily_reviews(db_session) == 1
    assert [call[0] for call in calls] == [user]
