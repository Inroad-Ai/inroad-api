"""arq cron job: starts goal runs that are waiting for a free slot under the
per-user concurrency cap. A fixed job id means one dispatcher at a time."""

from __future__ import annotations

from typing import Any

from arq import cron

from app.db.session import async_session_factory
from app.goals import dispatch

JOB_ID = "api-dispatch-pending-runs"


async def dispatch_pending_runs(ctx: dict[str, Any]) -> int:
    async with async_session_factory() as db:
        return await dispatch.dispatch_pending(db)


def cron_job() -> Any:
    return cron(
        dispatch_pending_runs,
        second={0, 30},
        job_id=JOB_ID,
        unique=True,
        run_at_startup=True,
        timeout=60,
    )
