"""Read-only administrator statistics."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.admin import stats as stats_db
from app.db.admin import stats_timeseries
from app.schemas.admin.stats import (
    AdminFunnelKey,
    AdminFunnelStep,
    AdminMetricValue,
    AdminStatsBucket,
    AdminStatsFunnel,
    AdminStatsOverview,
    AdminStatsRange,
    AdminStatsTimeseries,
    AdminTimeseriesMetric,
    AdminTimeseriesPoint,
)

_RANGE_LENGTHS: dict[AdminStatsRange, timedelta] = {
    "7d": timedelta(days=7),
    "30d": timedelta(days=30),
    "90d": timedelta(days=90),
}
_FUNNEL_LABELS: dict[AdminFunnelKey, str] = {
    "signups": "Signed up",
    "verified": "Verified email",
    "activated": "Added a resume",
    "researched": "Researched a company",
    "saved_company": "Saved a company",
    "outreach_sent": "Sent outreach",
}


def _bounds(range_: AdminStatsRange, now: datetime | None) -> tuple[datetime, datetime, datetime]:
    end_at = (now or datetime.now(UTC)).astimezone(UTC)
    start_at = end_at - _RANGE_LENGTHS[range_]
    return start_at, end_at, start_at - _RANGE_LENGTHS[range_]


def _metric(value: float | int, previous_value: float | int) -> AdminMetricValue:
    current = float(value)
    previous = float(previous_value)
    current_display = int(current) if current.is_integer() else round(current, 2)
    previous_display = int(previous) if previous.is_integer() else round(previous, 2)
    delta_percent = None if previous == 0 else round((current - previous) / previous * 100, 2)
    return AdminMetricValue(
        value=current_display,
        previous_value=previous_display,
        delta_percent=delta_percent,
    )


async def get_overview(
    db: AsyncSession,
    *,
    range_: AdminStatsRange,
    now: datetime | None = None,
) -> AdminStatsOverview:
    start_at, end_at, previous_start_at = _bounds(range_, now)
    values = await stats_db.overview(
        db,
        start_at=start_at,
        end_at=end_at,
        previous_start_at=previous_start_at,
    )
    # Aggregate dashboard reads are intentionally not audited (proposal §4.4).
    # They neither expose an individual user's data nor change persistent state.
    return AdminStatsOverview(
        range=range_,
        start_at=start_at,
        end_at=end_at,
        **{key: _metric(value["value"], value["previous_value"]) for key, value in values.items()},
    )


async def get_timeseries(
    db: AsyncSession,
    *,
    metric: AdminTimeseriesMetric,
    range_: AdminStatsRange,
    bucket: AdminStatsBucket,
    now: datetime | None = None,
) -> AdminStatsTimeseries:
    start_at, end_at, _ = _bounds(range_, now)
    points = await stats_timeseries.timeseries(
        db, metric=metric, bucket=bucket, start_at=start_at, end_at=end_at
    )
    return AdminStatsTimeseries(
        metric=metric,
        range=range_,
        bucket=bucket,
        start_at=start_at,
        end_at=end_at,
        points=[AdminTimeseriesPoint.model_validate(point) for point in points],
    )


async def get_funnel(
    db: AsyncSession,
    *,
    range_: AdminStatsRange,
    now: datetime | None = None,
) -> AdminStatsFunnel:
    start_at, end_at, _ = _bounds(range_, now)
    values = await stats_db.funnel(db, start_at=start_at, end_at=end_at)
    signups = values["signups"]
    return AdminStatsFunnel(
        range=range_,
        start_at=start_at,
        end_at=end_at,
        steps=[
            AdminFunnelStep(
                key=key,
                label=_FUNNEL_LABELS[key],
                users=values[key],
                conversion_rate=round(values[key] / signups * 100, 2) if signups else None,
            )
            for key in _FUNNEL_LABELS
        ],
    )
