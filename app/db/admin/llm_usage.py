"""Cross-user administrator reads for safe LLM accounting only."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import and_, func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.llm_usage_event import LLMUsageEvent


async def user_summary(db: AsyncSession, *, user_id: UUID) -> dict[str, int]:
    row = (
        (
            await db.execute(
                select(
                    func.count(LLMUsageEvent.id).label("events"),
                    func.coalesce(func.sum(LLMUsageEvent.input_tokens), 0).label("input_tokens"),
                    func.coalesce(func.sum(LLMUsageEvent.output_tokens), 0).label("output_tokens"),
                    func.coalesce(func.sum(LLMUsageEvent.latency_ms), 0).label("latency_ms"),
                ).where(LLMUsageEvent.user_id == user_id)
            )
        )
        .mappings()
        .one()
    )
    return {key: int(value) for key, value in row.items()}


async def list_user_recent(
    db: AsyncSession,
    *,
    user_id: UUID,
    before: tuple[datetime, UUID] | None = None,
    limit: int = 25,
) -> list[LLMUsageEvent]:
    statement = (
        select(LLMUsageEvent)
        .where(LLMUsageEvent.user_id == user_id)
        .order_by(LLMUsageEvent.created_at.desc(), LLMUsageEvent.id.desc())
    )
    if before is not None:
        created_at, event_id = before
        statement = statement.where(
            or_(
                LLMUsageEvent.created_at < created_at,
                and_(LLMUsageEvent.created_at == created_at, LLMUsageEvent.id < event_id),
            )
        )
    statement = statement.limit(limit)
    return list((await db.scalars(statement)).all())


async def overview(
    db: AsyncSession, *, start_at: datetime, end_at: datetime
) -> tuple[dict[str, int], list[dict[str, int | str]], list[dict[str, int | datetime]]]:
    totals = (
        (
            await db.execute(
                select(
                    func.count(LLMUsageEvent.id).label("events"),
                    func.coalesce(func.sum(LLMUsageEvent.input_tokens), 0).label("input_tokens"),
                    func.coalesce(func.sum(LLMUsageEvent.output_tokens), 0).label("output_tokens"),
                    func.coalesce(func.sum(LLMUsageEvent.latency_ms), 0).label("latency_ms"),
                    func.count(LLMUsageEvent.id)
                    .filter(LLMUsageEvent.outcome == "succeeded")
                    .label("succeeded"),
                ).where(LLMUsageEvent.created_at >= start_at, LLMUsageEvent.created_at < end_at)
            )
        )
        .mappings()
        .one()
    )
    providers = list(
        (
            await db.execute(
                select(
                    LLMUsageEvent.provider,
                    LLMUsageEvent.model,
                    LLMUsageEvent.key_source,
                    func.count(LLMUsageEvent.id).label("events"),
                    func.coalesce(func.sum(LLMUsageEvent.input_tokens), 0).label("input_tokens"),
                    func.coalesce(func.sum(LLMUsageEvent.output_tokens), 0).label("output_tokens"),
                )
                .where(LLMUsageEvent.created_at >= start_at, LLMUsageEvent.created_at < end_at)
                .group_by(LLMUsageEvent.provider, LLMUsageEvent.model, LLMUsageEvent.key_source)
                .order_by(func.count(LLMUsageEvent.id).desc(), LLMUsageEvent.provider)
            )
        )
        .mappings()
        .all()
    )
    daily = list(
        (
            await db.execute(
                text(
                    """
                    WITH buckets AS (
                        SELECT generate_series(
                            date_trunc('day', CAST(:start_at AS timestamptz) AT TIME ZONE 'UTC'),
                            date_trunc(
                                'day',
                                (CAST(:end_at AS timestamptz) - interval '1 microsecond')
                                AT TIME ZONE 'UTC'
                            ),
                            interval '1 day'
                        ) AS bucket_start
                    ), aggregates AS (
                        SELECT date_trunc('day', created_at AT TIME ZONE 'UTC') AS bucket_start,
                               count(*)::integer AS events,
                               coalesce(sum(input_tokens), 0)::integer AS input_tokens,
                               coalesce(sum(output_tokens), 0)::integer AS output_tokens
                        FROM llm_usage_events
                        WHERE created_at >= CAST(:start_at AS timestamptz)
                          AND created_at < CAST(:end_at AS timestamptz)
                        GROUP BY bucket_start
                    )
                    SELECT buckets.bucket_start AT TIME ZONE 'UTC' AS bucket_start,
                           coalesce(aggregates.events, 0)::integer AS events,
                           coalesce(aggregates.input_tokens, 0)::integer AS input_tokens,
                           coalesce(aggregates.output_tokens, 0)::integer AS output_tokens
                    FROM buckets LEFT JOIN aggregates USING (bucket_start)
                    ORDER BY buckets.bucket_start
                    """
                ),
                {"start_at": start_at, "end_at": end_at},
            )
        )
        .mappings()
        .all()
    )
    return (
        {key: int(value) for key, value in totals.items()},
        [dict(row) for row in providers],
        [dict(row) for row in daily],
    )


async def purpose_overview(
    db: AsyncSession, *, start_at: datetime, end_at: datetime
) -> tuple[list[dict[str, int | str]], list[dict[str, int | str | datetime]]]:
    """Totals per purpose, and per purpose per UTC day (days with no events
    are left out; the caller fills them in)."""
    in_range = (LLMUsageEvent.created_at >= start_at, LLMUsageEvent.created_at < end_at)
    purposes = list(
        (
            await db.execute(
                select(
                    LLMUsageEvent.purpose,
                    func.count(LLMUsageEvent.id).label("events"),
                    func.count(LLMUsageEvent.id)
                    .filter(LLMUsageEvent.outcome == "succeeded")
                    .label("succeeded"),
                    func.coalesce(func.sum(LLMUsageEvent.input_tokens), 0).label("input_tokens"),
                    func.coalesce(func.sum(LLMUsageEvent.output_tokens), 0).label("output_tokens"),
                    func.coalesce(func.sum(LLMUsageEvent.latency_ms), 0).label("latency_ms"),
                    func.count(func.distinct(LLMUsageEvent.user_id)).label("users"),
                )
                .where(*in_range)
                .group_by(LLMUsageEvent.purpose)
                .order_by(func.count(LLMUsageEvent.id).desc(), LLMUsageEvent.purpose)
            )
        )
        .mappings()
        .all()
    )
    day = func.date_trunc("day", func.timezone("UTC", LLMUsageEvent.created_at))
    daily = list(
        (
            await db.execute(
                select(
                    day.label("bucket_start"),
                    LLMUsageEvent.purpose,
                    func.count(LLMUsageEvent.id).label("events"),
                    func.coalesce(func.sum(LLMUsageEvent.input_tokens), 0).label("input_tokens"),
                    func.coalesce(func.sum(LLMUsageEvent.output_tokens), 0).label("output_tokens"),
                )
                .where(*in_range)
                .group_by(day, LLMUsageEvent.purpose)
                .order_by(day, LLMUsageEvent.purpose)
            )
        )
        .mappings()
        .all()
    )
    return (
        [
            {key: value if key == "purpose" else int(value) for key, value in row.items()}
            for row in purposes
        ],
        [dict(row) for row in daily],
    )
