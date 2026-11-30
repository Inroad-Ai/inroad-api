"""The per-user monthly cap on provider lookups: Apollo and Hunter calls
spend the user's own credits, so a runaway loop or a scripted client must
not drain them."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.core.settings import settings
from app.db import enrichment_usage as usage_db


def current_month(now: datetime | None = None) -> datetime:
    moment = now or datetime.now(UTC)
    return moment.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


async def spend_lookup(db: AsyncSession, *, user_id: UUID) -> None:
    """Counts one provider lookup before it is made; raises 429
    enrichment_cap_reached when the month's cap is already used up."""
    month = current_month().date()
    cap = settings.enrichment_monthly_cap
    if await usage_db.try_spend_lookup(db, user_id=user_id, month=month, cap=cap):
        return
    used = await usage_db.lookups_used(db, user_id=user_id, month=month)
    raise AppError(
        "enrichment_cap_reached",
        f"You have used all {cap} contact lookups for this month. They reset on the 1st.",
        status_code=429,
        details={"cap": cap, "used": used},
    )
