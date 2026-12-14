"""arq cron job: fails pipeline runs left pending or running past their
kind's limit, e.g. after a worker crash or a job that was never queued.
Without it such a run spins forever, and for outreach it would also block
a redraft, since a click reuses the active run."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from arq import cron

from app.db import pipeline_run as pipeline_run_db
from app.db.session import async_session_factory
from app.jobs.timeouts import STALE_RUN_AFTER
from app.services.onboarding import drafts as onboarding_drafts

JOB_ID = "api-expire-stale-runs"
MINUTES = set(range(0, 60, 5))
ERROR_CODE = "run_expired"
ERROR_MESSAGE = "This took too long and was stopped. Try again."


async def expire_stale_runs(ctx: dict[str, Any]) -> dict[str, int]:
    now = datetime.now(UTC)
    expired: dict[str, int] = {}
    async with async_session_factory() as db:
        for kind, limit in STALE_RUN_AFTER.items():
            expired[kind] = await pipeline_run_db.fail_stale_runs(
                db, kind=kind, older_than=now - limit, error=ERROR_MESSAGE, error_code=ERROR_CODE
            )
    async with async_session_factory() as db:
        expired["onboarding_drafts"] = await onboarding_drafts.purge_expired(db)
    return expired


def cron_job() -> Any:
    return cron(
        expire_stale_runs,
        minute=MINUTES,
        job_id=JOB_ID,
        unique=True,
        run_at_startup=True,
        timeout=60,
    )
