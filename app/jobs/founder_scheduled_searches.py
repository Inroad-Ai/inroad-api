"""arq cron job: starts the founder searches whose daily or weekly time has come."""

from __future__ import annotations

from typing import Any

from arq import cron

from app.db.session import async_session_factory
from app.journeys.founder import search_controls

JOB_ID = "api-founder-scheduled-searches"


async def founder_scheduled_searches(ctx: dict[str, Any]) -> int:
    async with async_session_factory() as db:
        return await search_controls.run_due(db)


def cron_job() -> Any:
    return cron(
        founder_scheduled_searches,
        minute={5, 20, 35, 50},
        job_id=JOB_ID,
        unique=True,
        timeout=600,
    )
