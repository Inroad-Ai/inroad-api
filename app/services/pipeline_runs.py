"""Starting a pipeline run the same way for every kind: reuse an active run
for the same subject, otherwise record a new one and queue its job."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from redis.exceptions import RedisError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.arq_pool import get_arq_pool
from app.core.errors import AppError
from app.db import pipeline_run as pipeline_run_db
from app.models.pipeline_run import PipelineRun

_QUEUE_UNAVAILABLE = AppError(
    "queue_unavailable",
    "Background work is unavailable right now. Try again in a moment.",
    status_code=503,
)


async def start_run(
    db: AsyncSession,
    *,
    user_id: UUID,
    goal_id: UUID | None = None,
    kind: str,
    job_name: str,
    job_args: tuple[Any, ...] = (),
    params: dict[str, Any] | None = None,
) -> PipelineRun:
    """The job is called with the run id first, then `job_args`. `goal_id` is
    None for a run that belongs to the user, not to a goal."""
    active = await pipeline_run_db.find_active_run(
        db, user_id=user_id, goal_id=goal_id, kind=kind, params=params
    )
    if active is not None:
        return active

    run = await pipeline_run_db.create_pipeline_run(
        db, user_id=user_id, goal_id=goal_id, kind=kind, params=params
    )
    try:
        await get_arq_pool().enqueue_job(job_name, str(run.id), *job_args)
    except (RedisError, OSError) as exc:
        # Otherwise the run sits pending with no job behind it.
        await pipeline_run_db.mark_finished(
            db,
            run_id=run.id,
            status="failed",
            error=_QUEUE_UNAVAILABLE.message,
            error_code=_QUEUE_UNAVAILABLE.code,
        )
        raise _QUEUE_UNAVAILABLE from exc
    return run
