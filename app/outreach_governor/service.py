from __future__ import annotations

from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.settings import settings
from app.db import send_guard as guard_db
from app.outreach_governor.rules import Mailbox


async def mailbox_health(db: AsyncSession, *, user_id: UUID, now: datetime) -> Mailbox:
    """From the same bounce count the send guard pauses on."""
    bounced = await guard_db.recent_bounces(
        db,
        user_id=user_id,
        window=settings.send_bounce_window,
        since=now - timedelta(days=settings.send_bounce_days),
    )
    if bounced >= settings.send_bounce_limit:
        return Mailbox.paused
    return Mailbox.strained if bounced else Mailbox.healthy
