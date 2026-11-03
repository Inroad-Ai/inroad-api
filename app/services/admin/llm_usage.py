from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.admin import llm_usage as llm_usage_db
from app.schemas.admin.llm import (
    AdminLLMUsageOverview,
    AdminLLMUsagePoint,
    AdminLLMUsageProvider,
    AdminLLMUsageTotals,
)
from app.schemas.admin.stats import AdminStatsRange

_RANGE_LENGTHS: dict[AdminStatsRange, timedelta] = {
    "7d": timedelta(days=7),
    "30d": timedelta(days=30),
    "90d": timedelta(days=90),
}


async def get_overview(
    db: AsyncSession, *, range_: AdminStatsRange, now: datetime | None = None
) -> AdminLLMUsageOverview:
    end_at = (now or datetime.now(UTC)).astimezone(UTC)
    start_at = end_at - _RANGE_LENGTHS[range_]
    totals, providers, daily = await llm_usage_db.overview(db, start_at=start_at, end_at=end_at)
    return AdminLLMUsageOverview(
        range=range_,
        start_at=start_at,
        end_at=end_at,
        totals=AdminLLMUsageTotals(**totals),
        by_provider=[AdminLLMUsageProvider(**row) for row in providers],
        daily=[AdminLLMUsagePoint(**row) for row in daily],
    )
