"""arq cron job: fails pipeline runs left pending or running past their
kind's limit, e.g. after a worker crash or a job that was never queued.
Without it such a run spins forever, and for outreach it would also block
a redraft, since a click reuses the active run."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from arq import cron

from app.billing import credits
from app.db import pipeline_run as pipeline_run_db
from app.db.session import async_session_factory
from app.jobs.timeouts import AGENTS_PICKUP_LIMIT, AGENTS_SEARCH_KINDS, STALE_RUN_AFTER
from app.services import profile_name_search
from app.services.agent_runs import AGENTS, SEEN
from app.services.onboarding import drafts as onboarding_drafts

JOB_ID = "api-expire-stale-runs"
MINUTES = set(range(60))
ERROR_CODE = "run_expired"
ERROR_MESSAGE = "This took too long and was stopped. Try again."
UNSEEN_CODE = "agents_unavailable"
UNSEEN_MESSAGE = "The search did not start. Try again in a few minutes."


async def expire_stale_runs(ctx: dict[str, Any]) -> dict[str, int]:
    now = datetime.now(UTC)
    expired: dict[str, int] = {}
    async with async_session_factory() as db:
        for kind, limit in STALE_RUN_AFTER.items():
            expired[kind] = await pipeline_run_db.fail_stale_runs(
                db, kind=kind, older_than=now - limit, error=ERROR_MESSAGE, error_code=ERROR_CODE
            )
        expired["agents_unseen"] = await pipeline_run_db.fail_unseen_runs(
            db,
            to=AGENTS,
            seen_key=SEEN,
            kinds=AGENTS_SEARCH_KINDS,
            older_than=now - AGENTS_PICKUP_LIMIT,
            error=UNSEEN_MESSAGE,
            error_code=UNSEEN_CODE,
        )
    async with async_session_factory() as db:
        expired["charges_returned"] = await credits.return_failed(db)
    async with async_session_factory() as db:
        expired["onboarding_drafts"] = await onboarding_drafts.purge_expired(db)
        expired["name_matches"] = await profile_name_search.purge_unanswered(db)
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
