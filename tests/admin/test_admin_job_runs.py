"""One job_runs row per try: how the worker hooks tell a failure from a success."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.admin_panel import job_runs
from app.admin_panel.models import JobRun

FAILED = "%6.2fs ! %s failed, %s: %s"


@pytest.fixture
def worker(db_session, monkeypatch):
    """Runs one job through the hooks. Like a cron, it leaves no result in Redis."""

    class Session:
        async def __aenter__(self):
            return db_session

        async def __aexit__(self, *exc) -> None:
            return None

    monkeypatch.setattr(job_runs, "async_session_factory", Session)
    monkeypatch.setattr(logging.getLogger("arq.worker"), "level", logging.INFO)

    async def run(job_id: str, function: str, *line: object) -> JobRun:
        class Job:
            def __init__(self, *args, **kwargs) -> None: ...

            async def info(self):
                return SimpleNamespace(function=function)

            async def result_info(self):
                return None

        monkeypatch.setattr(job_runs, "Job", Job)
        ctx = {"job_id": job_id, "redis": None, "job_try": 1, "enqueue_time": datetime.now(UTC)}
        await job_runs.on_job_start(ctx)
        if line:
            logging.getLogger("arq.worker").error(*line)
        await job_runs.after_job_end(ctx)
        return await db_session.scalar(
            select(JobRun).where(JobRun.job_id == job_id).execution_options(populate_existing=True)
        )

    return run


async def test_a_failed_cron_is_recorded_as_failed(worker):
    # arq names a cron in its log by the function alone, not by the job id.
    name = "cron:send_scheduled"
    row = await worker("api-send-scheduled", name, FAILED, 0.1, name, "ValueError", "broke")
    assert (row.status, row.error, row.is_cron) == ("failed", "ValueError: broke", True)


async def test_a_failed_job_keeps_only_the_first_line_of_its_error(worker):
    message = "duplicate key\nDETAIL: Key (email)=(someone@example.com) already exists."
    row = await worker("j1", "sync_ratings", FAILED, 0.1, "j1:sync_ratings", "Error", message)
    assert (row.status, row.error) == ("failed", "Error: duplicate key")


async def test_a_job_without_a_failure_line_succeeded(worker):
    row = await worker("j2", "sync_ratings")
    assert (row.status, row.error) == ("succeeded", None)


async def test_the_cleanup_cron_removes_rows_older_than_the_panel_shows(worker, db_session):
    old = JobRun(
        service="inroad-api",
        function="old",
        job_id="old",
        started_at=datetime.now(UTC) - timedelta(days=91),
    )
    db_session.add(old)
    await db_session.flush()
    await worker("api-expire-stale-runs", "cron:expire_stale_runs")
    left = set(await db_session.scalars(select(JobRun.function)))
    assert left == {"cron:expire_stale_runs"}
