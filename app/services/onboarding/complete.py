"""Finishing onboarding: one call saves the profile, creates the goal for the
chosen journey, starts its first search if it has one, and drops the draft.
Safe to send twice: a second call finds what the first made."""

from __future__ import annotations

import logging
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.goals import db as goals_db
from app.goals import service as goals_service
from app.goals.runs import STARTABLE_BY_GOAL, start_goal_run
from app.goals.schemas import GoalCreate, GoalOut
from app.journeys.registry import get_journey
from app.models.goal import Goal
from app.models.pipeline_run import PipelineRun
from app.schemas.onboarding import OnboardingCompleteIn, OnboardingCompleteOut
from app.schemas.pipeline import PipelineRunOut
from app.schemas.profile import ProfileOut
from app.services import profile as profile_service
from app.services.onboarding import drafts
from app.services.pipeline_runs import QUEUE_UNAVAILABLE

logger = logging.getLogger(__name__)


async def _ensure_goal(db: AsyncSession, *, user_id: UUID, body: OnboardingCompleteIn) -> Goal:
    spec = get_journey(body.journey)

    async def existing() -> Goal | None:
        goals = await goals_db.list_goals(db, user_id=user_id)
        return next((g for g in goals if g.journey == body.journey and g.status != "done"), None)

    if (goal := await existing()) is not None:
        return goal
    try:
        return await goals_service.create_goal(
            db,
            user_id=user_id,
            body=GoalCreate(
                journey=body.journey, title=spec.default_title or spec.label, intent=body.intent
            ),
        )
    except AppError as exc:
        # A parallel submit made it first.
        if exc.code != "goal_duplicate" or (goal := await existing()) is None:
            raise
        return goal


async def _start_first_search(db: AsyncSession, *, user_id: UUID, goal: Goal) -> PipelineRun | None:
    kinds = [k for k in get_journey(goal.journey).run_kinds if k in STARTABLE_BY_GOAL]
    if not kinds:
        return None
    try:
        return await start_goal_run(db, user_id=user_id, goal_id=goal.id, kind=kinds[0])
    except AppError as exc:
        # The profile and goal are saved; the dashboard can start the search.
        if exc.code != QUEUE_UNAVAILABLE.code:
            raise
        logger.warning("first search was not started for user %s", user_id)
        return None


async def complete(
    db: AsyncSession, *, user_id: UUID, body: OnboardingCompleteIn
) -> OnboardingCompleteOut:
    # Checked first so a bad answer saves nothing.
    goals_service.validate_intent(body.journey, body.intent)

    if await profile_service.has_profile(db, user_id=user_id):
        profile = await profile_service.get_profile(db, user_id=user_id)
    else:
        profile = await profile_service.save_profile(db, user_id=user_id, data=body.profile)
    goal = await _ensure_goal(db, user_id=user_id, body=body)
    run = await _start_first_search(db, user_id=user_id, goal=goal)
    await drafts.discard(db, user_id=user_id)
    return OnboardingCompleteOut(
        profile=ProfileOut.from_profile(profile),
        goal=GoalOut.model_validate(goal),
        run=PipelineRunOut.model_validate(run) if run is not None else None,
    )
