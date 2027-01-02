"""Opening a run for inroad-agents to work on, under the same limits as a run a
person starts: the slots a user may hold at once, and the journey's quota."""

from __future__ import annotations

from typing import Any
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from app.admin_panel import guards as admin_guards
from app.billing import credits
from app.core.errors import AppError
from app.core.rate_limit import RateLimit, enforce
from app.core.settings import settings
from app.db import pipeline_run as pipeline_run_db
from app.models.pipeline_run import PipelineRun

AGENTS = "inroad-agents"
# Set on a run's params the first time agents acts on it.
SEEN = "agents_seen"
# 409, not 429: inroad-agents reads 409 as "a search is already running".
RUNS_AT_LIMIT = AppError(
    "runs_at_limit",
    "Another search is still running. Try again when it finishes.",
    status_code=409,
)


async def open_handed_off(
    db: AsyncSession,
    *,
    user_id: UUID,
    goal_id: UUID,
    kind: str,
    quota: RateLimit,
    params: dict[str, Any] | None = None,
    subject: str = "",
) -> PipelineRun:
    await pipeline_run_db.lock_user_runs(db, user_id=user_id)
    await admin_guards.require_runs_allowed(db, user_id)
    if await pipeline_run_db.count_in_flight(db, user_id=user_id) >= (
        settings.max_concurrent_runs_per_user
    ):
        raise RUNS_AT_LIMIT
    await enforce(quota, str(user_id))
    run_id = uuid4()
    await credits.charge_run(db, user_id=user_id, kind=kind, run_id=run_id)
    return await pipeline_run_db.create_handed_off_run(
        db,
        user_id=user_id,
        goal_id=goal_id,
        kind=kind,
        to=AGENTS,
        params=params,
        subject=subject,
        run_id=run_id,
    )
