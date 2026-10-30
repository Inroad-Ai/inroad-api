"""Single-statement aggregate queries used only by the administrator API."""

# ruff: noqa: E501

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.schemas.connection import LLM_CONNECTION_PROVIDERS


async def overview(
    db: AsyncSession,
    *,
    start_at: datetime,
    end_at: datetime,
    previous_start_at: datetime,
) -> dict[str, Any]:
    """Return every local KPI in one statement, including its prior period."""
    result = await db.execute(
        text(
            """
            WITH bounds AS (
                SELECT
                    CAST(:start_at AS timestamptz) AS current_start,
                    CAST(:end_at AS timestamptz) AS current_end,
                    CAST(:previous_start_at AS timestamptz) AS previous_start
            ), metric_values AS (
                SELECT
                    'signups' AS key,
                    (SELECT count(*) FROM users, bounds
                     WHERE users.created_at >= current_start AND users.created_at < current_end)::double precision AS current_value,
                    (SELECT count(*) FROM users, bounds
                     WHERE users.created_at >= previous_start AND users.created_at < current_start)::double precision AS previous_value
                UNION ALL SELECT
                    'verified_signups',
                    (SELECT count(*) FROM users, bounds
                     WHERE users.email_verified_at >= current_start AND users.email_verified_at < current_end)::double precision,
                    (SELECT count(*) FROM users, bounds
                     WHERE users.email_verified_at >= previous_start AND users.email_verified_at < current_start)::double precision
                UNION ALL SELECT
                    'activated_users',
                    (SELECT count(*) FROM profiles, bounds
                     WHERE profiles.resume_parsed_json IS NOT NULL
                       AND profiles.created_at >= current_start AND profiles.created_at < current_end)::double precision,
                    (SELECT count(*) FROM profiles, bounds
                     WHERE profiles.resume_parsed_json IS NOT NULL
                       AND profiles.created_at >= previous_start AND profiles.created_at < current_start)::double precision
                UNION ALL SELECT
                    'researching_users',
                    (SELECT count(DISTINCT research_runs.user_id) FROM research_runs, bounds
                     WHERE research_runs.created_at >= current_start AND research_runs.created_at < current_end)::double precision,
                    (SELECT count(DISTINCT research_runs.user_id) FROM research_runs, bounds
                     WHERE research_runs.created_at >= previous_start AND research_runs.created_at < current_start)::double precision
                UNION ALL SELECT
                    'active_users_7d',
                    (SELECT count(DISTINCT active_user_id) FROM (
                        SELECT research_runs.user_id AS active_user_id FROM research_runs, bounds
                        WHERE research_runs.created_at >= current_end - interval '7 days' AND research_runs.created_at < current_end
                        UNION
                        SELECT companies.user_id FROM companies, bounds
                        WHERE companies.created_at >= current_end - interval '7 days' AND companies.created_at < current_end
                        UNION
                        SELECT outreach_drafts.user_id FROM outreach_drafts, bounds
                        WHERE outreach_drafts.created_at >= current_end - interval '7 days' AND outreach_drafts.created_at < current_end
                    ) AS active_users)::double precision,
                    -- This KPI always compares consecutive seven-day windows,
                    -- regardless of whether the dashboard range is 7d, 30d,
                    -- or 90d.
                    (SELECT count(DISTINCT active_user_id) FROM (
                        SELECT research_runs.user_id AS active_user_id FROM research_runs, bounds
                        WHERE research_runs.created_at >= current_end - interval '14 days' AND research_runs.created_at < current_end - interval '7 days'
                        UNION
                        SELECT companies.user_id FROM companies, bounds
                        WHERE companies.created_at >= current_end - interval '14 days' AND companies.created_at < current_end - interval '7 days'
                        UNION
                        SELECT outreach_drafts.user_id FROM outreach_drafts, bounds
                        WHERE outreach_drafts.created_at >= current_end - interval '14 days' AND outreach_drafts.created_at < current_end - interval '7 days'
                    ) AS active_users)::double precision
                UNION ALL SELECT
                    'research_runs',
                    (SELECT count(*) FROM research_runs, bounds
                     WHERE research_runs.created_at >= current_start AND research_runs.created_at < current_end)::double precision,
                    (SELECT count(*) FROM research_runs, bounds
                     WHERE research_runs.created_at >= previous_start AND research_runs.created_at < current_start)::double precision
                UNION ALL SELECT
                    'research_runs_from_cache',
                    (SELECT count(*) FROM research_runs, bounds
                     WHERE research_runs.from_cache IS TRUE AND research_runs.created_at >= current_start AND research_runs.created_at < current_end)::double precision,
                    (SELECT count(*) FROM research_runs, bounds
                     WHERE research_runs.from_cache IS TRUE AND research_runs.created_at >= previous_start AND research_runs.created_at < current_start)::double precision
                UNION ALL SELECT
                    'research_runs_partial',
                    (SELECT count(*) FROM research_runs, bounds
                     WHERE research_runs.partial IS TRUE AND research_runs.created_at >= current_start AND research_runs.created_at < current_end)::double precision,
                    (SELECT count(*) FROM research_runs, bounds
                     WHERE research_runs.partial IS TRUE AND research_runs.created_at >= previous_start AND research_runs.created_at < current_start)::double precision
                UNION ALL SELECT
                    'research_latency_p50_ms',
                    (SELECT COALESCE(percentile_cont(0.5) WITHIN GROUP (ORDER BY research_runs.elapsed_ms), 0)
                     FROM research_runs, bounds
                     WHERE research_runs.from_cache IS FALSE AND research_runs.created_at >= current_start AND research_runs.created_at < current_end),
                    (SELECT COALESCE(percentile_cont(0.5) WITHIN GROUP (ORDER BY research_runs.elapsed_ms), 0)
                     FROM research_runs, bounds
                     WHERE research_runs.from_cache IS FALSE AND research_runs.created_at >= previous_start AND research_runs.created_at < current_start)
                UNION ALL SELECT
                    'research_latency_p95_ms',
                    (SELECT COALESCE(percentile_cont(0.95) WITHIN GROUP (ORDER BY research_runs.elapsed_ms), 0)
                     FROM research_runs, bounds
                     WHERE research_runs.from_cache IS FALSE AND research_runs.created_at >= current_start AND research_runs.created_at < current_end),
                    (SELECT COALESCE(percentile_cont(0.95) WITHIN GROUP (ORDER BY research_runs.elapsed_ms), 0)
                     FROM research_runs, bounds
                     WHERE research_runs.from_cache IS FALSE AND research_runs.created_at >= previous_start AND research_runs.created_at < current_start)
                UNION ALL SELECT
                    'pipeline_success_rate',
                    (SELECT COALESCE(100.0 * count(*) FILTER (WHERE pipeline_runs.status = 'completed') /
                        NULLIF(count(*) FILTER (WHERE pipeline_runs.status IN ('completed', 'failed')), 0), 0)
                     FROM pipeline_runs, bounds
                     WHERE pipeline_runs.finished_at >= current_start AND pipeline_runs.finished_at < current_end),
                    (SELECT COALESCE(100.0 * count(*) FILTER (WHERE pipeline_runs.status = 'completed') /
                        NULLIF(count(*) FILTER (WHERE pipeline_runs.status IN ('completed', 'failed')), 0), 0)
                     FROM pipeline_runs, bounds
                     WHERE pipeline_runs.finished_at >= previous_start AND pipeline_runs.finished_at < current_start)
                UNION ALL SELECT
                    'outreach_drafts',
                    (SELECT count(*) FROM outreach_drafts, bounds
                     WHERE outreach_drafts.created_at >= current_start AND outreach_drafts.created_at < current_end)::double precision,
                    (SELECT count(*) FROM outreach_drafts, bounds
                     WHERE outreach_drafts.created_at >= previous_start AND outreach_drafts.created_at < current_start)::double precision
                UNION ALL SELECT
                    'outreach_sent',
                    (SELECT count(*) FROM outreach_drafts, bounds
                     WHERE outreach_drafts.sent_at >= current_start AND outreach_drafts.sent_at < current_end)::double precision,
                    (SELECT count(*) FROM outreach_drafts, bounds
                     WHERE outreach_drafts.sent_at >= previous_start AND outreach_drafts.sent_at < current_start)::double precision
                UNION ALL SELECT
                    'saved_companies',
                    (SELECT count(*) FROM companies, bounds
                     WHERE companies.created_at >= current_start AND companies.created_at < current_end)::double precision,
                    (SELECT count(*) FROM companies, bounds
                     WHERE companies.created_at >= previous_start AND companies.created_at < current_start)::double precision
                UNION ALL SELECT
                    'byok_users',
                    (SELECT count(DISTINCT connections.user_id) FROM connections
                     WHERE connections.provider = ANY(CAST(:llm_providers AS text[]))
                       AND connections.status = 'connected')::double precision,
                    (SELECT count(DISTINCT connections.user_id) FROM connections
                     WHERE connections.provider = ANY(CAST(:llm_providers AS text[]))
                       AND connections.status = 'connected')::double precision
                UNION ALL SELECT
                    'alerts_delivered',
                    (SELECT count(*) FROM notifications, bounds
                     WHERE notifications.created_at >= current_start AND notifications.created_at < current_end)::double precision,
                    (SELECT count(*) FROM notifications, bounds
                     WHERE notifications.created_at >= previous_start AND notifications.created_at < current_start)::double precision
                UNION ALL SELECT
                    'alerts_opened',
                    (SELECT count(*) FROM notifications, bounds
                     WHERE notifications.opened_at >= current_start AND notifications.opened_at < current_end)::double precision,
                    (SELECT count(*) FROM notifications, bounds
                     WHERE notifications.opened_at >= previous_start AND notifications.opened_at < current_start)::double precision
            )
            SELECT key, current_value, previous_value FROM metric_values
            """
        ),
        {
            "start_at": start_at,
            "end_at": end_at,
            "previous_start_at": previous_start_at,
            "llm_providers": list(LLM_CONNECTION_PROVIDERS),
        },
    )
    return {
        row["key"]: {
            "value": row["current_value"],
            "previous_value": row["previous_value"],
        }
        for row in result.mappings()
    }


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


async def funnel(
    db: AsyncSession, *, start_at: datetime, end_at: datetime
) -> dict[str, int]:
    """Count each funnel stage for exactly one signup cohort in one statement."""
    row = (
        await db.execute(
            text(
                """
                WITH cohort AS (
                    SELECT users.id, users.email_verified_at
                    FROM users
                    WHERE users.created_at >= CAST(:start_at AS timestamptz)
                      AND users.created_at < CAST(:end_at AS timestamptz)
                )
                SELECT
                    count(*)::integer AS signups,
                    count(*) FILTER (WHERE cohort.email_verified_at IS NOT NULL)::integer AS verified,
                    count(*) FILTER (WHERE EXISTS (
                        SELECT 1 FROM profiles
                        WHERE profiles.user_id = cohort.id AND profiles.resume_parsed_json IS NOT NULL
                    ))::integer AS activated,
                    count(*) FILTER (WHERE EXISTS (
                        SELECT 1 FROM research_runs WHERE research_runs.user_id = cohort.id
                    ))::integer AS researched,
                    count(*) FILTER (WHERE EXISTS (
                        SELECT 1 FROM companies WHERE companies.user_id = cohort.id
                    ))::integer AS saved_company,
                    count(*) FILTER (WHERE EXISTS (
                        SELECT 1 FROM outreach_drafts
                        WHERE outreach_drafts.user_id = cohort.id AND outreach_drafts.sent_at IS NOT NULL
                    ))::integer AS outreach_sent
                FROM cohort
                """
            ),
            {"start_at": start_at, "end_at": end_at},
        )
    ).mappings().one()
    return dict(row)
