"""Finishing onboarding: one call saves the profile, creates the goal for the
chosen journey, starts its first search if it has one, and drops the draft.
Safe to send twice: a second call finds what the first made."""

from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.analytics import Event, capture
from app.core.errors import AppError
from app.goals import db as goals_db
from app.goals import service as goals_service
from app.goals.runs import STARTABLE_BY_GOAL, start_requested_run
from app.goals.schemas import GoalCreate, GoalOut
from app.journeys.registry import get_journey
from app.models.goal import Goal
from app.models.pipeline_run import PipelineRun
from app.models.profile import Profile
from app.schemas.onboarding import OnboardingCompleteIn, OnboardingCompleteOut
from app.schemas.pipeline import PipelineRunOut
from app.schemas.profile import ProfileOut
from app.services import goal_research, profile_edits
from app.services import profile as profile_service
from app.services.onboarding import drafts
from app.services.pipeline_runs import QUEUE_UNAVAILABLE

logger = logging.getLogger(__name__)

_FROM_DRAFT = {"company": "company", "role": "headline"}


async def _existing_goal(db: AsyncSession, *, user_id: UUID, journey: str) -> Goal | None:
    goals = await goals_db.list_goals(db, user_id=user_id)
    return next((g for g in goals if g.journey == journey and g.status != "done"), None)


def _title(template: str, intent: dict[str, Any]) -> str:
    try:
        return template.format(**{k: str(v).strip() for k, v in intent.items()})[:120]
    except (KeyError, IndexError, ValueError):
        return ""


async def _create_goal(
    db: AsyncSession, *, user_id: UUID, body: OnboardingCompleteIn, finishes_setup: bool
) -> Goal:
    spec = get_journey(body.journey)
    try:
        goal = await goals_service.create_goal(
            db,
            user_id=user_id,
            body=GoalCreate(
                journey=body.journey,
                title=_title(spec.title_from_intent, body.intent)
                or body.title.strip()
                or spec.default_title
                or spec.label,
                intent=body.intent,
            ),
        )
    except AppError as exc:
        # A parallel submit made it first.
        goal = await _existing_goal(db, user_id=user_id, journey=body.journey)
        if exc.code != "goal_duplicate" or goal is None:
            raise
        return goal
    # Here, so of two submits at once only the one that made the goal is counted.
    if finishes_setup:
        capture(Event.onboarding_completed, user_id=user_id, journey=body.journey)
    return goal


async def _start_first_search(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, journey: str
) -> PipelineRun | None:
    kinds = [k for k in get_journey(journey).run_kinds if k in STARTABLE_BY_GOAL]
    if not kinds:
        return None
    try:
        return await start_requested_run(db, user_id=user_id, goal_id=goal_id, kind=kinds[0])
    except AppError as exc:
        # The profile and goal are saved; the dashboard can start the search.
        if exc.code not in (QUEUE_UNAVAILABLE.code, "rate_limited"):
            raise
        logger.warning("first search was not started for user %s", user_id)
        return None


async def _keep_found_work(db: AsyncSession, *, user_id: UUID, profile: Profile) -> Profile:
    """Setup shows the company and role it found, or the person typed, but the profile
    they are saved with has no place for them in the request. Empty fields take them."""
    draft = await drafts.get_draft(db, user_id=user_id)
    if draft is None:
        return profile
    values = {
        column: row.value[:200]
        for row in draft.rows
        if (column := _FROM_DRAFT.get(row.key))
        and row.value
        and row.basis != "guess"
        and not getattr(profile, column)
    }
    if not values:
        return profile
    return await profile_edits.apply(db, user_id=user_id, columns=values)


async def complete(
    db: AsyncSession, *, user_id: UUID, body: OnboardingCompleteIn, start_search: bool = True
) -> OnboardingCompleteOut:
    # Checked first so a bad answer saves nothing.
    goals_service.validate_intent(body.journey, body.intent)

    goal = await _existing_goal(db, user_id=user_id, journey=body.journey)
    onboarded = bool(
        await goals_db.list_goals(db, user_id=user_id)
    ) and await profile_service.has_profile(db, user_id=user_id)
    if onboarded:
        # Already onboarded, on any journey: keep the stored profile.
        profile = await profile_service.get_profile(db, user_id=user_id)
    else:
        profile = await profile_service.save_profile(db, user_id=user_id, data=body.profile)
        profile = await _keep_found_work(db, user_id=user_id, profile=profile)
    is_new = goal is None
    if goal is None:
        goal = await _create_goal(db, user_id=user_id, body=body, finishes_setup=not onboarded)
    # Built before the run starts: a lost start race rolls back and expires these.
    profile_out = ProfileOut.from_profile(profile)
    goal_out = GoalOut.model_validate(goal)
    run = (
        await _start_first_search(db, user_id=user_id, goal_id=goal.id, journey=goal.journey)
        if start_search
        else None
    )
    run_out = PipelineRunOut.model_validate(run) if run is not None else None
    if start_search and is_new:
        await goal_research.start_on_create(user_id=user_id, goal=goal_out)
    await drafts.discard(db, user_id=user_id)
    return OnboardingCompleteOut(profile=profile_out, goal=goal_out, run=run_out)
