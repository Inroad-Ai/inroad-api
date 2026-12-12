from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.db import pipeline_run as pipeline_run_db
from app.goals import service as goals_service
from app.journeys.registry import get_journey
from app.models.pipeline_run import PipelineRun
from app.services import pipeline_runs as pipeline_runs_service

_RUN_NOT_FOUND = AppError("run_not_found", "Run not found", status_code=404)


async def start_goal_run(
    db: AsyncSession,
    *,
    user_id: UUID,
    goal_id: UUID,
    kind: str,
    params: dict[str, Any] | None = None,
) -> PipelineRun:
    """One active run per user, goal and kind: a second start returns the run
    already in flight."""
    goal = await goals_service.get_goal(db, user_id=user_id, goal_id=goal_id)
    if goal.status != "active":
        raise AppError("goal_not_active", "Resume this goal before running it.", status_code=409)
    spec = get_journey(goal.journey)
    if kind not in spec.run_kinds:
        raise AppError("unknown_run_kind", f"No run kind called {kind!r}.", status_code=422)
    return await pipeline_runs_service.start_run(
        db,
        user_id=user_id,
        goal_id=goal.id,
        kind=kind,
        job_name=spec.pipelines[kind],
        job_args=(str(user_id), str(goal.id)),
        params=params,
    )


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
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, kind: str
) -> PipelineRun:
    await goals_service.get_goal(db, user_id=user_id, goal_id=goal_id)
    run = await pipeline_run_db.get_latest_run(db, user_id=user_id, goal_id=goal_id, kind=kind)
    if run is None:
        raise _RUN_NOT_FOUND
    return run
