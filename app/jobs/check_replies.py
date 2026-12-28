"""arq cron: every 30 minutes, queues one reply check per person with a sent
thread to watch. Each check is its own small job, so a large user base is
many short jobs that run in parallel and retry alone, not one long loop."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from arq import cron
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.arq_pool import get_arq_pool
from app.db.session import async_session_factory
from app.journeys.founder import emails as founder_emails
from app.services import reply_tracking

logger = logging.getLogger(__name__)

JOB_ID = "api-check-replies"


async def fan_out(db: AsyncSession) -> int:
    queued = 0
    for user_id in await reply_tracking.users_to_check(db):
        await get_arq_pool().enqueue_job("check_user_replies_job", str(user_id))
        queued += 1
    return queued


async def check_replies(ctx: dict[str, Any]) -> int:
    async with async_session_factory() as db:
        return await fan_out(db)


async def check_user_replies_job(ctx: dict[str, Any], user_id: str) -> int:
    async with async_session_factory() as db:
        since = datetime.now(UTC)
        try:
            marked = await reply_tracking.check_replies(db, user_id=UUID(user_id))
        except Exception:  # noqa: BLE001 - one mailbox failing must not hide the rest
            logger.warning("reply check failed for a user", exc_info=True)
            await db.rollback()
            return 0
        if marked:
            try:
                await founder_emails.send_answers(db, user_id=UUID(user_id), since=since)
            except Exception:  # noqa: BLE001 - the answers are recorded either way
                logger.warning("founder answer email failed", exc_info=True)
                await db.rollback()
        return marked


def cron_job() -> Any:
    return cron(
        check_replies,
        minute={5, 35},
        job_id=JOB_ID,
        unique=True,
        timeout=120,
    )
