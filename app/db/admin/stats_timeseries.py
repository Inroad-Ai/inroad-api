"""Bucketed time-series aggregates for the administrator API, one statement each."""

# ruff: noqa: E501

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


async def timeseries(
    db: AsyncSession,
    *,
    metric: str,
    bucket: str,
    start_at: datetime,
    end_at: datetime,
) -> list[dict[str, Any]]:
    """Return UTC, zero-filled date_trunc aggregates in one SQL statement.

    The selected interval is half-open.  Its first and final *calendar*
    buckets are included, so a seven-day range evaluated mid-day contains
    eight daily buckets (the two partial boundary days plus six full days).
    This preserves the actual UTC time gap instead of allowing charts to
    collapse days with no activity.
    """
    statements = {
        "signups": """
            WITH bounds AS (
                SELECT
                    date_trunc(CAST(:bucket AS text), CAST(:start_at AS timestamptz) AT TIME ZONE 'UTC') AS first_bucket,
                    date_trunc(CAST(:bucket AS text), (CAST(:end_at AS timestamptz) - interval '1 microsecond') AT TIME ZONE 'UTC') AS last_bucket,
                    CASE WHEN :bucket = 'day' THEN interval '1 day' ELSE interval '1 week' END AS bucket_size
            ), buckets AS (
                SELECT generate_series(first_bucket, last_bucket, bucket_size) AS bucket_start FROM bounds
            ), aggregates AS (
                SELECT date_trunc(CAST(:bucket AS text), users.created_at AT TIME ZONE 'UTC') AS bucket_start,
                       count(*)::integer AS value
                FROM users
                WHERE users.created_at >= CAST(:start_at AS timestamptz)
                  AND users.created_at < CAST(:end_at AS timestamptz)
                GROUP BY bucket_start
            )
            SELECT buckets.bucket_start AT TIME ZONE 'UTC' AS bucket_start,
                   COALESCE(aggregates.value, 0)::integer AS value,
                   NULL::integer AS from_cache, NULL::integer AS partial,
                   NULL::integer AS fresh_complete, NULL::integer AS fresh_partial,
                   NULL::integer AS cached_complete, NULL::integer AS cached_partial,
                   NULL::integer AS completed, NULL::integer AS failed
            FROM buckets LEFT JOIN aggregates USING (bucket_start)
            ORDER BY buckets.bucket_start
        """,
        "research_runs": """
            WITH bounds AS (
                SELECT
                    date_trunc(CAST(:bucket AS text), CAST(:start_at AS timestamptz) AT TIME ZONE 'UTC') AS first_bucket,
                    date_trunc(CAST(:bucket AS text), (CAST(:end_at AS timestamptz) - interval '1 microsecond') AT TIME ZONE 'UTC') AS last_bucket,
                    CASE WHEN :bucket = 'day' THEN interval '1 day' ELSE interval '1 week' END AS bucket_size
            ), buckets AS (
                SELECT generate_series(first_bucket, last_bucket, bucket_size) AS bucket_start FROM bounds
            ), aggregates AS (
                SELECT date_trunc(CAST(:bucket AS text), research_runs.created_at AT TIME ZONE 'UTC') AS bucket_start,
                       count(*)::integer AS value,
                       count(*) FILTER (WHERE research_runs.from_cache IS TRUE)::integer AS from_cache,
                       count(*) FILTER (WHERE research_runs.partial IS TRUE)::integer AS partial,
                       count(*) FILTER (WHERE research_runs.from_cache IS FALSE AND research_runs.partial IS FALSE)::integer AS fresh_complete,
                       count(*) FILTER (WHERE research_runs.from_cache IS FALSE AND research_runs.partial IS TRUE)::integer AS fresh_partial,
                       count(*) FILTER (WHERE research_runs.from_cache IS TRUE AND research_runs.partial IS FALSE)::integer AS cached_complete,
                       count(*) FILTER (WHERE research_runs.from_cache IS TRUE AND research_runs.partial IS TRUE)::integer AS cached_partial
                FROM research_runs
                WHERE research_runs.created_at >= CAST(:start_at AS timestamptz)
                  AND research_runs.created_at < CAST(:end_at AS timestamptz)
                GROUP BY bucket_start
            )
            SELECT buckets.bucket_start AT TIME ZONE 'UTC' AS bucket_start,
                   COALESCE(aggregates.value, 0)::integer AS value,
                   COALESCE(aggregates.from_cache, 0)::integer AS from_cache,
                   COALESCE(aggregates.partial, 0)::integer AS partial,
                   COALESCE(aggregates.fresh_complete, 0)::integer AS fresh_complete,
                   COALESCE(aggregates.fresh_partial, 0)::integer AS fresh_partial,
                   COALESCE(aggregates.cached_complete, 0)::integer AS cached_complete,
                   COALESCE(aggregates.cached_partial, 0)::integer AS cached_partial,
                   NULL::integer AS completed, NULL::integer AS failed
            FROM buckets LEFT JOIN aggregates USING (bucket_start)
            ORDER BY buckets.bucket_start
        """,
        "pipeline_outcomes": """
            WITH bounds AS (
                SELECT
                    date_trunc(CAST(:bucket AS text), CAST(:start_at AS timestamptz) AT TIME ZONE 'UTC') AS first_bucket,
                    date_trunc(CAST(:bucket AS text), (CAST(:end_at AS timestamptz) - interval '1 microsecond') AT TIME ZONE 'UTC') AS last_bucket,
                    CASE WHEN :bucket = 'day' THEN interval '1 day' ELSE interval '1 week' END AS bucket_size
            ), buckets AS (
                SELECT generate_series(first_bucket, last_bucket, bucket_size) AS bucket_start FROM bounds
            ), aggregates AS (
                SELECT date_trunc(CAST(:bucket AS text), pipeline_runs.finished_at AT TIME ZONE 'UTC') AS bucket_start,
                       count(*) FILTER (WHERE pipeline_runs.status IN ('completed', 'failed'))::integer AS value,
                       count(*) FILTER (WHERE pipeline_runs.status = 'completed')::integer AS completed,
                       count(*) FILTER (WHERE pipeline_runs.status = 'failed')::integer AS failed
                FROM pipeline_runs
                WHERE pipeline_runs.finished_at >= CAST(:start_at AS timestamptz)
                  AND pipeline_runs.finished_at < CAST(:end_at AS timestamptz)
                  AND pipeline_runs.status IN ('completed', 'failed')
                GROUP BY bucket_start
            )
            SELECT buckets.bucket_start AT TIME ZONE 'UTC' AS bucket_start,
                   COALESCE(aggregates.value, 0)::integer AS value,
                   NULL::integer AS from_cache, NULL::integer AS partial,
                   NULL::integer AS fresh_complete, NULL::integer AS fresh_partial,
                   NULL::integer AS cached_complete, NULL::integer AS cached_partial,
                   COALESCE(aggregates.completed, 0)::integer AS completed,
                   COALESCE(aggregates.failed, 0)::integer AS failed
            FROM buckets LEFT JOIN aggregates USING (bucket_start)
            ORDER BY buckets.bucket_start
        """,
    }
    result = await db.execute(
        text(statements[metric]), {"bucket": bucket, "start_at": start_at, "end_at": end_at}
    )
    return [dict(row) for row in result.mappings()]
