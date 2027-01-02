from __future__ import annotations

import logging
from typing import Any
from uuid import UUID, uuid4

from redis.exceptions import RedisError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin_panel import guards as admin_guards
from app.billing import credits
from app.core.errors import AppError
from app.core.rate_limit import enforce
from app.core.rate_limit_policies import MATCH_PER_USER, MEET_PEOPLE_RUN_PER_USER
from app.db import pipeline_run as pipeline_run_db
from app.goals import dispatch
from app.goals import service as goals_service
from app.goals.schemas import GoalUpdate
from app.journeys.registry import get_journey, job_for
from app.models.goal import Goal
from app.models.pipeline_run import PipelineRun
from app.pipelines.job_seeker.services import readiness
from app.services import agents_client, goal_research
from app.services.pipeline_runs import QUEUE_UNAVAILABLE

# Kinds a person can start with only a goal. Others need params (a draft needs a
# person) and have their own routes.
STARTABLE_BY_GOAL = frozenset({"company_match", "meet_people_find"})

# Kinds that start by themselves when a goal is created, so its page has
# results waiting. Company matching stays a button: it needs the user's profile.
FIRST_SEARCH_ON_CREATE = frozenset({"meet_people_find"})

logger = logging.getLogger(__name__)

_RUN_NOT_FOUND = AppError("run_not_found", "Run not found", status_code=404)


async def start_goal_run(
    db: AsyncSession,
    *,
    user_id: UUID,
    goal_id: UUID,
    kind: str,
    params: dict[str, Any] | None = None,
    subject: str = "",
) -> PipelineRun:
    """One active run per user, goal, kind and subject: a second start returns
    the run already in flight. The subject tells apart runs of one kind that
    are about different things, like drafts for different people."""
    goal = await goals_service.get_goal(db, user_id=user_id, goal_id=goal_id)
    if goal.status != "active":
        raise AppError("goal_not_active", "Resume this goal before running it.", status_code=409)
    if job_for(goal.journey, kind) is None or (params is None and kind not in STARTABLE_BY_GOAL):
        raise AppError("unknown_run_kind", f"No run kind called {kind!r}.", status_code=422)
    active = await pipeline_run_db.find_active_run(
        db, user_id=user_id, goal_id=goal_id, kind=kind, params=params, subject=subject
    )
    if active is not None:
        return active
    await admin_guards.require_runs_allowed(db, user_id)
    run_id = uuid4()
    try:
        # Saved by the same commit as the run: neither exists without the other.
        await credits.charge_run(db, user_id=user_id, kind=kind, run_id=run_id)
        run = await pipeline_run_db.create_pipeline_run(
            db,
            user_id=user_id,
            goal_id=goal_id,
            kind=kind,
            params=params,
            subject=subject,
            run_id=run_id,
        )
    except IntegrityError:
        # A concurrent start won the unique index: hand back its run.
        await db.rollback()
        active = await pipeline_run_db.find_active_run(
            db, user_id=user_id, goal_id=goal_id, kind=kind, params=params, subject=subject
        )
        if active is None:
            raise
        return active
    try:
        await dispatch.try_dispatch(db, run)
    except (RedisError, OSError) as exc:
        logger.exception("queue unavailable, %s run failed", kind)
        await pipeline_run_db.mark_finished(
            db,
            run_id=run.id,
            status="failed",
            error=QUEUE_UNAVAILABLE.message,
            error_code=QUEUE_UNAVAILABLE.code,
        )
        raise QUEUE_UNAVAILABLE from exc
    await db.refresh(run)
    return run


async def start_requested_run(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, kind: str
) -> PipelineRun:
    """A run started from the goal alone. A meet people search spends its daily
    quota on whichever of these paths starts it; its own route charges it itself."""
    if kind == "meet_people_find":
        await enforce(MEET_PEOPLE_RUN_PER_USER, str(user_id))
    return await start_goal_run(db, user_id=user_id, goal_id=goal_id, kind=kind)


async def get_goal_run(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, run_id: UUID
) -> PipelineRun:
    await goals_service.get_goal(db, user_id=user_id, goal_id=goal_id)
    run = await pipeline_run_db.get_pipeline_run(
        db, user_id=user_id, run_id=run_id, goal_id=goal_id
    )
    if run is None:
        raise _RUN_NOT_FOUND
    return run


async def get_latest_goal_run(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, kind: str, subject: str | None = None
) -> PipelineRun:
    await goals_service.get_goal(db, user_id=user_id, goal_id=goal_id)
    run = await pipeline_run_db.get_latest_run(
        db, user_id=user_id, goal_id=goal_id, kind=kind, subject=subject
    )
    if run is None:
        raise _RUN_NOT_FOUND
    return run


async def edit_goal(db: AsyncSession, *, user_id: UUID, goal_id: UUID, body: GoalUpdate) -> Goal:
    """Saves the edit. When agents runs goals and the edit changed what the goal
    searches for, a new search starts, so results follow the goal."""
    before = (await goals_service.get_goal(db, user_id=user_id, goal_id=goal_id)).intent_version
    goal = await goals_service.update_goal(db, user_id=user_id, goal_id=goal_id, body=body)
    if goal.intent_version == before or goal.status != "active":
        return goal
    await goal_research.restart_on_edit(db, user_id=user_id, goal=goal)
    if not agents_client.available():
        return goal
    for kind in sorted(STARTABLE_BY_GOAL & set(get_journey(goal.journey).run_kinds)):
        try:
            # The same quota as the find-matches button, so edits can't start searches past it.
            await enforce(MATCH_PER_USER, str(user_id))
            await start_requested_run(db, user_id=user_id, goal_id=goal.id, kind=kind)
        except AppError as exc:  # the edit is saved; the person can start the search again
            logger.warning("search after a goal edit did not start: %s", exc.code)
    return goal


async def start_first_search(db: AsyncSession, *, user_id: UUID, goal: Goal) -> PipelineRun | None:
    """Starts the goal's first search when its journey has one that goes by
    itself. The goal is already saved: a search that cannot start is logged,
    never raised, and the goal page offers the button."""
    first = set(FIRST_SEARCH_ON_CREATE)
    if goal.journey == "job_seeker" and goal.status == "active":
        # A job search without its required facts (roles, how and where to work) finds
        # nothing useful: the readiness banner asks for them and the button starts it later.
        ready = await readiness.get_readiness(db, user_id=user_id)
        if ready.level != "not_ready":
            first.add("company_match")
    kinds = sorted(first & set(get_journey(goal.journey).run_kinds))
    if not kinds or goal.status != "active":
        return None
    try:
        if kinds[0] == "company_match":
            # The find-matches allowance: making goals must not start searches past it.
            await enforce(MATCH_PER_USER, str(user_id))
        return await start_requested_run(db, user_id=user_id, goal_id=goal.id, kind=kinds[0])
    except AppError as exc:
        logger.warning("first search did not start for user %s: %s", user_id, exc.code)
        return None
