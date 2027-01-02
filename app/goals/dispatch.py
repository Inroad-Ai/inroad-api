from __future__ import annotations

import logging

from redis.exceptions import RedisError
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin_panel import guards as admin_guards
from app.core.arq_pool import get_arq_pool
from app.core.settings import settings
from app.db import pipeline_run as pipeline_run_db
from app.goals import db as goals_db
from app.journeys.registry import job_for
from app.models.pipeline_run import PipelineRun

logger = logging.getLogger(__name__)
_BATCH = 200


async def try_dispatch(db: AsyncSession, run: PipelineRun) -> bool:
    """Queues the run's job if its user has a free slot and its goal is
    active. False means it keeps waiting. A queue failure raises, so the
    caller decides whether the run fails or is tried again."""
    assert run.goal_id is not None
    await pipeline_run_db.lock_user_runs(db, user_id=run.user_id)
    try:
        if await pipeline_run_db.count_in_flight(db, user_id=run.user_id) >= (
            settings.max_concurrent_runs_per_user
        ):
            return False
        goal = await goals_db.get_goal(db, user_id=run.user_id, goal_id=run.goal_id)
        if goal is None or goal.status != "active":
            return False
        if await admin_guards.runs_held(db, run.user_id):
            return False
        job_name = job_for(goal.journey, run.kind)
        await get_arq_pool().enqueue_job(job_name, str(run.id), str(run.user_id), str(goal.id))
        await pipeline_run_db.mark_enqueued(db, user_id=run.user_id, run_id=run.id)
        return True
    finally:
        await db.commit()


async def dispatch_pending(db: AsyncSession) -> int:
    """Starts waiting runs, oldest first, while their users have free slots."""
    started = 0
    for run in await pipeline_run_db.list_waiting_runs(db, limit=_BATCH):
        try:
            started += await try_dispatch(db, run)
        except (RedisError, OSError):
            logger.warning("queue unavailable, %s runs left waiting", run.kind)
            break
    return started
