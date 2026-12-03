"""Typed, local-only statistics returned by the administrator API."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel

AdminStatsRange = Literal["7d", "30d", "90d"]
AdminStatsBucket = Literal["day", "week"]
AdminTimeseriesMetric = Literal["signups", "research_runs", "pipeline_outcomes"]
AdminFunnelKey = Literal[
    "signups", "verified", "activated", "researched", "saved_company", "outreach_sent"
]


class AdminMetricValue(BaseModel):
    """A metric for the selected range and its equal-length predecessor."""

    value: int | float
    previous_value: int | float
    delta_percent: float | None = None


class AdminStatsOverview(BaseModel):
    range: AdminStatsRange
    start_at: datetime
    end_at: datetime
    signups: AdminMetricValue
    verified_signups: AdminMetricValue
    activated_users: AdminMetricValue
    researching_users: AdminMetricValue
    active_users_7d: AdminMetricValue
    research_runs: AdminMetricValue
    research_runs_from_cache: AdminMetricValue
    research_runs_partial: AdminMetricValue
    research_latency_p50_ms: AdminMetricValue
    research_latency_p95_ms: AdminMetricValue
    pipeline_success_rate: AdminMetricValue
    outreach_drafts: AdminMetricValue
    outreach_sent: AdminMetricValue
    saved_companies: AdminMetricValue
    byok_users: AdminMetricValue
    alerts_delivered: AdminMetricValue
    alerts_opened: AdminMetricValue


class AdminTimeseriesPoint(BaseModel):
    bucket_start: datetime
    value: int | None = None
    from_cache: int | None = None
    partial: int | None = None
    fresh_complete: int | None = None
    fresh_partial: int | None = None
    cached_complete: int | None = None
    cached_partial: int | None = None
    completed: int | None = None
    failed: int | None = None


class AdminStatsTimeseries(BaseModel):
    metric: AdminTimeseriesMetric
    range: AdminStatsRange
    bucket: AdminStatsBucket
    start_at: datetime
    end_at: datetime
    points: list[AdminTimeseriesPoint]


class AdminFunnelStep(BaseModel):
    key: AdminFunnelKey
    label: str
    users: int
    conversion_rate: float | None = None


class AdminStatsFunnel(BaseModel):
    range: AdminStatsRange
    start_at: datetime
    end_at: datetime
    steps: list[AdminFunnelStep]
