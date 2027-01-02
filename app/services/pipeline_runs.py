"""Starting a pipeline run the same way for every kind: reuse an active run
for the same subject, otherwise record a new one and queue its job."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from redis.exceptions import RedisError
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin_panel import guards as admin_guards
from app.core.arq_pool import get_arq_pool
from app.core.errors import AppError
from app.db import pipeline_run as pipeline_run_db
from app.jobs.timeouts import STALE_RUN_AFTER
from app.models.pipeline_run import PipelineRun

logger = logging.getLogger(__name__)

QUEUE_UNAVAILABLE = AppError(
    "queue_unavailable",
    "Background work is unavailable right now. Try again in a moment.",
    status_code=503,
)

# A working worker starts a lookup within seconds. Still waiting after this, no worker took it.
_PICKUP_LIMIT = timedelta(seconds=30)


def stalled(run: PipelineRun, *, now: datetime) -> bool:
    """A run no worker took, or one past its time limit, never finishes by itself. The sweep
    fails it too, but the sweep runs on the same worker, so it never comes when that is down."""
    if run.status == "pending" and run.started_at is None:
        return run.created_at < now - _PICKUP_LIMIT
    if run.status == "running" and run.started_at is not None:
        return run.started_at < now - STALE_RUN_AFTER[run.kind]
    return False


async def start_run(
    db: AsyncSession,
    *,
    user_id: UUID,
    kind: str,
    job_name: str,
    job_args: tuple[Any, ...] = (),
    params: dict[str, Any] | None = None,
) -> PipelineRun:
    """For a run that belongs to the user, not to a goal (goal runs start in
    goals/runs.py). The job is called with the run id first, then `job_args`."""
    active = await pipeline_run_db.find_active_run(
        db, user_id=user_id, goal_id=None, kind=kind, params=params
    )
    if active is not None:
        return active

    await admin_guards.require_runs_allowed(db, user_id)
    run = await pipeline_run_db.create_pipeline_run(
        db, user_id=user_id, goal_id=None, kind=kind, params=params
    )
    try:
        await get_arq_pool().enqueue_job(job_name, str(run.id), *job_args)
    except (RedisError, OSError) as exc:
        logger.exception("queue unavailable, %s run failed", kind)
        # Otherwise the run sits pending with no job behind it.
        await pipeline_run_db.mark_finished(
            db,
            run_id=run.id,
            status="failed",
            error=QUEUE_UNAVAILABLE.message,
            error_code=QUEUE_UNAVAILABLE.code,
        )
        raise QUEUE_UNAVAILABLE from exc
    return run
