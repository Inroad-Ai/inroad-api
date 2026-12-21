"""The nightly routine: at the hour a person chose, in their own time zone,
draft first messages for the day's best contacts, up to their daily limit. In
automatic sending mode the draft job then applies the usual rules, so the
routine itself never sends anything."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.db import users as users_db
from app.goals import db as goals_db
from app.journeys.loader import load
from app.journeys.registry import get_journey
from app.models.goal import Goal
from app.routines import db
from app.routines.schedule import is_due
from app.services import agent_sending
from app.services import outreach as outreach_service

logger = logging.getLogger(__name__)

# The same rule the daily review uses: nobody who stopped using Inroad keeps
# getting drafts written for them.
ACTIVE_WITHIN = timedelta(days=14)


async def _candidates(db_: AsyncSession, *, user_id: UUID, goal: Goal, limit: int) -> list[UUID]:
    path = get_journey(goal.journey).draft_candidates
    if path:
        return await load(path)(db_, user_id=user_id, goal_id=goal.id, limit=limit)
    contacts = await agent_sending.fresh_contacts(
        db_, user_id=user_id, goal_id=goal.id, limit=limit
    )
    return [contact.person_id for contact in contacts]


async def run_for_user(db_: AsyncSession, *, user_id: UUID, daily_limit: int) -> int:
    """Starts a draft for each of the user's best contacts without a message,
    across their active goals, at most `daily_limit`. Returns how many."""
    started = 0
    for goal in await goals_db.list_goals(db_, user_id=user_id):
        if goal.status != "active" or started >= daily_limit:
            continue
        person_ids = await _candidates(db_, user_id=user_id, goal=goal, limit=daily_limit - started)
        for person_id in person_ids:
            try:
                await outreach_service.start_outreach_draft_run(
                    db_, user_id=user_id, goal_id=goal.id, person_id=person_id
                )
            except AppError as exc:  # one contact's refusal must not stop the rest
                logger.warning("routine draft not started: %s", exc.code)
                continue
            started += 1
    return started


async def run_due(db_: AsyncSession, *, now: datetime | None = None) -> int:
    """Runs the routine for everyone whose hour it is. Returns drafts started."""
    now = now or datetime.now(UTC)
    due = [
        r
        for r in await db.enabled_routines(db_)
        if is_due(now=now, timezone=r.timezone, hour=r.hour, last_run_at=r.last_run_at)
    ]
    if not due:
        return 0
    active = await users_db.users_signed_in_since(db_, since=now - ACTIVE_WITHIN)
    total = 0
    for routine in due:
        if routine.user_id not in active:
            continue
        # Marked first: a crash halfway must not run the night a second time.
        await db.mark_ran(db_, user_id=routine.user_id, at=now)
        try:
            total += await run_for_user(
                db_, user_id=routine.user_id, daily_limit=routine.daily_limit
            )
        except Exception:
            await db_.rollback()
            logger.exception("routine failed for a user")
    return total
