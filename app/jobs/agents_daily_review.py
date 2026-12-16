"""arq cron job: the daily review hand-off to inroad-agents. Off unless
INROAD_AGENTS_DAILY_REVIEW_ENABLED; agents keeps it to one review per user a day."""

from __future__ import annotations

from typing import Any

from arq import cron

from app.core.settings import settings
from app.db.session import async_session_factory
from app.services import agent_reviews

JOB_ID = "api-agents-daily-review"


async def agents_daily_review(ctx: dict[str, Any]) -> int:
    async with async_session_factory() as db:
        return await agent_reviews.start_daily_reviews(db)


def cron_job() -> Any:
    return cron(
        agents_daily_review,
        hour={settings.agents_daily_review_hour_utc},
        minute={0},
        job_id=JOB_ID,
        unique=True,
        timeout=600,
    )
