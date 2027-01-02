"""The worker-published schedule inventory and its admin status projection."""

from __future__ import annotations

import asyncio
import re
from datetime import UTC, datetime, timedelta
from typing import Literal

from pydantic import BaseModel, ValidationError
from redis.exceptions import RedisError
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin_panel import db as panel_db
from app.admin_panel import peers
from app.admin_panel.schemas import PeerState
from app.core.arq_pool import get_arq_pool
from app.core.settings import settings
from app.jobs.scheduled import (
    KEEP_SECONDS,
    DailyOutcome,
    OutcomeCounts,
    ScheduledJob,
    ScheduledJobsOut,
    ScheduledRun,
)
from app.jobs.scheduled import read as read_worker

Status = Literal["ok", "failed", "late", "running", "off", "not_running_here", "no_data"]
SERVICES = ("inroad-api", "inroad-sourcing", "inroad-intelligence", "inroad-agents")
_SNAPSHOTS: dict[str, tuple[datetime, ScheduledJobsOut]] = {}


class ScheduledJobView(ScheduledJob):
    service: str
    queue: str
    timezone: Literal["UTC"] = "UTC"
    status: Status
    reason: str
    late: bool = False
    expected_run_at: datetime | None = None
    grace_seconds: int = 180
    counts_24h: OutcomeCounts | None = None


class ScheduledJobsResponse(BaseModel):
    checked_at: datetime
    jobs: list[ScheduledJobView]
    peers: list[PeerState]


def project(job: ScheduledJob, worker: ScheduledJobsOut, now: datetime) -> ScheduledJobView:
    values = job.model_dump()
    values.update(service=worker.service, queue=worker.queue)
    if not job.history_available:
        values["counts_24h"] = None
    if not job.registered:
        return ScheduledJobView(
            **values, status="not_running_here", reason="This worker profile does not run this job."
        )
    if not job.enabled:
        return ScheduledJobView(**values, status="off", reason="Turned off in the worker settings.")
    coverage = job.history_started_at or worker.history_started_at
    if not worker.published_at or not coverage or not job.history_available:
        values["counts_24h"] = None
        return ScheduledJobView(
            **values, status="no_data", reason="No worker history is available yet."
        )
    last = job.last_run
    reference = max(coverage, last.started_at) if last else coverage
    expected = job.schedule.next(reference)
    if not last and job.run_at_startup:
        expected = coverage
    interval = (job.schedule.next(expected) - expected).total_seconds()
    grace = max(180, min(3600, int(interval / 10)))
    values.update(expected_run_at=expected, grace_seconds=grace)
    if last and last.status == "running":
        deadline = last.deadline_at or last.started_at + timedelta(seconds=job.timeout_seconds + 30)
        if now <= deadline:
            return ScheduledJobView(
                **values, status="running", reason="The worker is running this job."
            )
    if now > expected + timedelta(seconds=grace):
        return ScheduledJobView(
            **values,
            status="late",
            late=True,
            reason="The next scheduled run has not started within its grace period.",
        )
    if last and last.status in {"failed", "interrupted"}:
        return ScheduledJobView(
            **values, status="failed", reason="The latest run failed or was interrupted."
        )
    if not worker.worker_heartbeat:
        values["counts_24h"] = None
        return ScheduledJobView(
            **values, status="no_data", reason="The worker heartbeat is unavailable."
        )
    return ScheduledJobView(**values, status="ok", reason="The next run is scheduled.")


async def _worker(service: str) -> tuple[ScheduledJobsOut | None, PeerState]:
    now = datetime.now(UTC)
    if service == "inroad-api":
        try:
            body = await read_worker(get_arq_pool(), service=service, queue=settings.arq_queue_name)
        except (RedisError, RuntimeError, TimeoutError, OSError, ValueError):
            return None, PeerState(
                service=service,
                state="unavailable",
                checked_at=now,
                detail="scheduled_history_unavailable",
            )
        return body, PeerState(service=service, state="ok", checked_at=now)
    raw, state = await peers.call(
        service,
        "GET",
        "/admin/v1/scheduled-jobs",
        scope="observability:read" if service == "inroad-agents" else peers.ADMIN_SCOPE,
    )
    if raw is None:
        return None, state
    try:
        body = ScheduledJobsOut.model_validate(raw)
        if body.service != service:
            raise ValueError("Unexpected service")
    except (ValidationError, ValueError):
        return None, PeerState(
            service=service, state="unavailable", checked_at=now, detail="invalid_scheduled_history"
        )
    return body, state


async def _snapshot(service: str, value: ScheduledJobsOut | None = None) -> ScheduledJobsOut | None:
    key = f"scheduled:admin:peer:{service}"
    now = datetime.now(UTC)
    if value is not None:
        _SNAPSHOTS[service] = (now, value.model_copy(deep=True))
    try:
        async with asyncio.timeout(2):
            redis = get_arq_pool()
            if value is not None:
                await redis.set(key, value.model_dump_json(), ex=KEEP_SECONDS)
                return value
            raw = await redis.get(key)
            return ScheduledJobsOut.model_validate_json(raw) if raw else None
    except (RedisError, RuntimeError, TimeoutError, OSError, ValueError):
        # Keep the known inventory visible if the metadata Redis itself is unavailable.
        cached = _SNAPSHOTS.get(service)
        if cached and now - cached[0] <= timedelta(seconds=KEEP_SECONDS):
            return cached[1].model_copy(deep=True)
        return None


def unavailable(job: ScheduledJob, worker: ScheduledJobsOut) -> ScheduledJobView:
    values = job.model_dump()
    values.update(
        service=worker.service,
        queue=worker.queue,
        history_available=False,
        counts_24h=None,
        daily_outcomes=[],
        recent_runs=[],
        next_run_at=None,
    )
    return ScheduledJobView(
        **values,
        status="no_data",
        reason="This service is unavailable; the saved schedule may be out of date.",
    )


async def api_history(db: AsyncSession, worker: ScheduledJobsOut, now: datetime) -> None:
    """Read existing metadata without changing its 90-day retention or worker hooks."""
    catalog = {job.key: job for job in worker.jobs}
    if not catalog:
        return
    totals, daily, recent = await panel_db.scheduled_job_history(
        db, {key: job.timeout_seconds for key, job in catalog.items()}, now
    )
    allowed_counts = {
        "processed",
        "created",
        "updated",
        "deleted",
        "queued",
        "recovered",
        "failed",
        "skipped",
        "sent",
        "held",
        "expired",
        "ingested",
        "matched",
        "backfilled",
        "plans",
        "projects",
        "rows",
        "cleared",
        "count",
        "value",
    }
    for item in catalog.values():
        item.history_available = True
        item.tracking = "job_runs"
        item.history_started_at = worker.history_started_at
        item.counts_24h = OutcomeCounts()
        item.daily_outcomes = []
        item.recent_runs = []
        item.last_run = None
        item.last_success_at = None
    for row in totals:
        item = catalog[row.function]
        item.history_started_at = row.history_started_at
        item.last_success_at = row.last_success_at
        item.counts_24h = OutcomeCounts(
            succeeded=row.succeeded,
            failed=row.failed,
            interrupted=row.interrupted,
            skipped=row.skipped,
            running=row.running,
        )
    for row in daily:
        catalog[row.function].daily_outcomes.append(
            DailyOutcome(
                day=row.day,
                succeeded=row.succeeded,
                failed=row.failed,
                interrupted=row.interrupted,
                skipped=row.skipped,
                running=row.running,
            )
        )
    for row, status in recent:
        item = catalog[row.function]
        deadline = row.started_at + timedelta(seconds=item.timeout_seconds + 30)
        finished = (
            deadline if status == "interrupted" and row.finished_at is None else row.finished_at
        )
        error = None
        if status == "interrupted":
            error = "worker_interrupted"
        elif status == "failed":
            candidate = (row.error or "").partition(":")[0]
            error = (
                candidate
                if re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,70}(?:Error|Exception)", candidate)
                else "job_failed"
            )
        entry = ScheduledRun(
            id=str(row.id),
            job_try=row.job_try,
            status=status,
            started_at=row.started_at,
            finished_at=finished,
            deadline_at=deadline,
            duration_ms=max(0, int((finished - row.started_at).total_seconds() * 1000))
            if finished
            else None,
            error_code=error,
            counts={
                key: value
                for key, value in (row.summary or {}).items()
                if key in allowed_counts and isinstance(value, int) and not isinstance(value, bool)
            },
        )
        item.recent_runs.append(entry)
        if item.last_run is None:
            item.last_run = entry


async def overview(db: AsyncSession | None = None) -> ScheduledJobsResponse:
    now = datetime.now(UTC)
    results = await asyncio.gather(*(_worker(service) for service in SERVICES))
    jobs, states = [], []
    for service, (worker, state) in zip(SERVICES, results, strict=True):
        states.append(state)
        if worker:
            if service == "inroad-api" and db is not None:
                await api_history(db, worker, now)
            await _snapshot(service, worker)
            jobs.extend(project(job, worker, now) for job in worker.jobs)
        else:
            cached = await _snapshot(service)
            if cached:
                jobs.extend(unavailable(job, cached) for job in cached.jobs)
    return ScheduledJobsResponse(checked_at=now, jobs=jobs, peers=states)
