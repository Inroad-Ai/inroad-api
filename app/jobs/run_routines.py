"""arq cron job: starts each opted-in user's nightly routine at their hour.
Runs every 15 minutes; app/routines keeps a night from running twice."""

from __future__ import annotations

from typing import Any

from arq import cron

from app.db.session import async_session_factory
from app.routines import service

JOB_ID = "api-run-routines"


async def run_routines(ctx: dict[str, Any]) -> int:
    async with async_session_factory() as db:
        return await service.run_due(db)


def cron_job() -> Any:
    return cron(
        run_routines,
        minute={0, 15, 30, 45},
        job_id=JOB_ID,
        unique=True,
        timeout=600,
    )
