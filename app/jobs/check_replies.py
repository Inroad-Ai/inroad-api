"""arq cron job: looks for replies to sent outreach every 30 minutes."""

from __future__ import annotations

from typing import Any

from arq import cron

from app.db.session import async_session_factory
from app.services import reply_tracking

JOB_ID = "api-check-replies"


async def check_replies(ctx: dict[str, Any]) -> int:
    async with async_session_factory() as db:
        return await reply_tracking.check_all(db)


def cron_job() -> Any:
    return cron(
        check_replies,
        minute={5, 35},
        job_id=JOB_ID,
        unique=True,
        timeout=600,
    )
