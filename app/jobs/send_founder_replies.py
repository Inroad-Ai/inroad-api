"""arq cron: every minute, hands each founder with a reply due to their own job.
The times live in the database (journeys/founder/reply_schedule.py)."""

from __future__ import annotations

import asyncio
import logging
from typing import Any
from uuid import UUID, uuid4

from arq import cron
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.arq_pool import get_arq_pool
from app.db.session import async_session_factory
from app.jobs.locks import job_lock
from app.journeys.founder import reply_schedule

logger = logging.getLogger(__name__)

JOB_ID = "api-send-founder-replies"
SEND_TIMEOUT = 300


async def fan_out(db: AsyncSession) -> int:
    queued = 0
    for user_id in await reply_schedule.users_due(db):
        # Fresh ids recover from crashed arq jobs; the worker lease excludes overlap.
        await get_arq_pool().enqueue_job(
            "send_founder_reply_job",
            str(user_id),
            _job_id=f"send-founder-reply:{user_id}:{uuid4().hex}",
        )
        queued += 1
    return queued


async def send_founder_replies(ctx: dict[str, Any]) -> int:
    async with async_session_factory() as db:
        return await fan_out(db)


async def send_founder_reply_job(ctx: dict[str, Any], user_id: str) -> bool:
    async with job_lock(
        ctx["redis"], f"scheduled-send:send_founder_reply_job:{user_id}", SEND_TIMEOUT
    ) as acquired:
        if not acquired:
            return False
        async with asyncio.timeout(SEND_TIMEOUT), async_session_factory() as db:
            try:
                return await reply_schedule.send_due(db, user_id=UUID(user_id))
            except Exception:  # noqa: BLE001 - the claim stays, and is reported as unconfirmed
                logger.warning("scheduled send failed", exc_info=True)
                await db.rollback()
                return False


def cron_job() -> Any:
    return cron(send_founder_replies, second={45}, job_id=JOB_ID, unique=True, timeout=50)
