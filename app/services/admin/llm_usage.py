from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import cast

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.admin import llm_usage as llm_usage_db
from app.schemas.admin.llm import (
    AdminLLMUsageOverview,
    AdminLLMUsagePoint,
    AdminLLMUsageProvider,
    AdminLLMUsagePurpose,
    AdminLLMUsagePurposePoint,
    AdminLLMUsageTotals,
)
from app.schemas.admin.stats import AdminStatsRange

# Document reading purposes. Resume parsing records "resume_parse"; the
# Career Arc long-document reader records "career_arc_parse".
DOCUMENT_PURPOSES = ("resume_parse", "career_arc_parse")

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
    purposes, purpose_daily = await llm_usage_db.purpose_overview(
        db, start_at=start_at, end_at=end_at
    )
    return AdminLLMUsageOverview(
        range=range_,
        start_at=start_at,
        end_at=end_at,
        totals=AdminLLMUsageTotals.model_validate(totals),
        by_provider=[AdminLLMUsageProvider.model_validate(row) for row in providers],
        daily=[AdminLLMUsagePoint.model_validate(row) for row in daily],
        by_purpose=_by_purpose(
            purposes, purpose_daily, days=[point["bucket_start"] for point in daily]
        ),
    )


def _by_purpose(
    purposes: list[dict[str, int | str]],
    purpose_daily: list[dict[str, int | str | datetime]],
    *,
    days: list[datetime],
) -> list[AdminLLMUsagePurpose]:
    rows = {str(row["purpose"]): row for row in purposes}
    for purpose in DOCUMENT_PURPOSES:
        rows.setdefault(
            purpose,
            {
                "purpose": purpose,
                "events": 0,
                "succeeded": 0,
                "input_tokens": 0,
                "output_tokens": 0,
                "latency_ms": 0,
                "users": 0,
            },
        )
    by_day: dict[tuple[str, datetime], dict[str, int | str | datetime]] = {
        (str(row["purpose"]), _naive_utc(row["bucket_start"])): row for row in purpose_daily
    }
    result = []
    for purpose, row in rows.items():
        series = []
        for day in days:
            point = by_day.get((purpose, _naive_utc(day)))
            series.append(
                AdminLLMUsagePurposePoint(
                    bucket_start=day,
                    events=int(point["events"]) if point else 0,
                    input_tokens=int(point["input_tokens"]) if point else 0,
                    output_tokens=int(point["output_tokens"]) if point else 0,
                )
            )
        result.append(AdminLLMUsagePurpose.model_validate({**row, "daily": series}))
    return result


def _naive_utc(value: object) -> datetime:
    moment = cast(datetime, value)
    return moment.astimezone(UTC).replace(tzinfo=None) if moment.tzinfo else moment
