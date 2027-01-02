"""The cron sweep that fails runs stuck pending or running past their
kind's limit, and leaves everything else alone."""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import update

from app.db import pipeline_run as pipeline_run_db
from app.jobs import expire_stale_runs as job
from app.jobs.timeouts import AGENTS_PICKUP_LIMIT, STALE_RUN_AFTER
from app.jobs.worker import WorkerSettings
from app.models.pipeline_run import PipelineRun
from tests.helpers import make_user

pytestmark = pytest.mark.asyncio


async def _run_created_ago(db_session, user_id, kind: str, age: timedelta, status="pending"):
    run = await pipeline_run_db.create_pipeline_run(
        db_session, user_id=user_id, goal_id=None, kind=kind
    )
    await db_session.execute(
        update(PipelineRun)
        .where(PipelineRun.id == run.id)
        .values(created_at=datetime.now(UTC) - age, status=status)
    )
    await db_session.commit()
    return run


async def test_only_runs_past_their_kinds_limit_are_failed(db_session, monkeypatch):
    @asynccontextmanager
    async def fake_factory():
        yield db_session

    monkeypatch.setattr(job, "async_session_factory", fake_factory)
    user_id = await make_user(db_session, "sweep@runs.test")
    outreach_limit = STALE_RUN_AFTER["outreach_draft"]
    stale = await _run_created_ago(
        db_session, user_id, "outreach_draft", outreach_limit + timedelta(minutes=1)
    )
    fresh = await _run_created_ago(db_session, user_id, "outreach_draft", timedelta(minutes=1))
    # Older than the outreach limit, but a match run is allowed far longer.
    match = await _run_created_ago(
        db_session, user_id, "company_match", outreach_limit + timedelta(minutes=1)
    )
    done = await _run_created_ago(
        db_session, user_id, "outreach_draft", outreach_limit * 2, status="completed"
    )

    report = await job.expire_stale_runs({})

    assert report["outreach_draft"] == 1
    statuses = {}
    for run in (stale, fresh, match, done):
        fetched = await pipeline_run_db.get_pipeline_run(db_session, user_id=user_id, run_id=run.id)
        await db_session.refresh(fetched)
        statuses[run.id] = (fetched.status, fetched.error_code)
    assert statuses[stale.id] == ("failed", "run_expired")
    assert statuses[fresh.id] == ("pending", None)
    assert statuses[match.id] == ("pending", None)
    assert statuses[done.id] == ("completed", None)


async def test_a_search_agents_never_touched_is_failed_quickly(db_session, monkeypatch):
    @asynccontextmanager
    async def fake_factory():
        yield db_session

    monkeypatch.setattr(job, "async_session_factory", fake_factory)
    user_id = await make_user(db_session, "unseen@runs.test")

    async def handed_off(kind: str, age: timedelta, params=None):
        run = await _run_created_ago(db_session, user_id, kind, age, status="running")
        await db_session.execute(
            update(PipelineRun)
            .where(PipelineRun.id == run.id)
            .values(
                handed_off_to="inroad-agents",
                started_at=datetime.now(UTC) - age,
                params=params,
            )
        )
        await db_session.commit()
        return run

    old = AGENTS_PICKUP_LIMIT + timedelta(minutes=1)
    unseen = await handed_off("founder_customers", old)
    seen = await handed_off("meet_people_find", old, params={"agents_seen": True})
    young = await handed_off("company_match", timedelta(minutes=1))

    report = await job.expire_stale_runs({})

    assert report["agents_unseen"] == 1
    found = {}
    for run in (unseen, seen, young):
        fetched = await pipeline_run_db.get_pipeline_run(db_session, user_id=user_id, run_id=run.id)
        await db_session.refresh(fetched)
        found[run.id] = (fetched.status, fetched.error_code)
    assert found[unseen.id] == ("failed", "agents_unavailable")
    assert found[seen.id] == ("running", None)
    assert found[young.id] == ("running", None)


def test_the_worker_runs_the_sweep_every_minute():
    (cron,) = [
        c
        for c in WorkerSettings.cron_jobs
        if getattr(c.coroutine, "scheduled_original", c.coroutine) is job.expire_stale_runs
    ]
    assert cron.minute == set(range(60))
    # No fixed id: a run its worker never finished would hold it. The lease excludes overlap.
    assert (cron.unique, cron.job_id) == (True, None)
