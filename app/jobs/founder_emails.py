"""arq cron job: the founder's morning emails, for whoever's morning it is."""

from __future__ import annotations

from typing import Any

from arq import cron

from app.db.session import async_session_factory
from app.journeys.founder import emails

JOB_ID = "api-founder-emails"


async def founder_emails(ctx: dict[str, Any]) -> int:
    async with async_session_factory() as db:
        return await emails.send_morning(db)


def cron_job() -> Any:
    # Never retried: an email that may have gone out must not go twice.
    return cron(founder_emails, minute={15}, job_id=JOB_ID, unique=True, timeout=600, max_tries=1)
