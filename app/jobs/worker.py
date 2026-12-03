"""arq worker entrypoint: `arq app.jobs.worker.WorkerSettings`. Runs as its
own process alongside the FastAPI app - not started by it."""

from __future__ import annotations

from functools import wraps
from typing import Any

from arq import func
from arq.connections import RedisSettings

from app.core.settings import settings
from app.core.telemetry import capture_exception, init_observability
from app.jobs.draft_outreach import draft_outreach_job
from app.jobs.expire_stale_runs import cron_job as expire_stale_runs_cron
from app.jobs.match_companies import match_companies
from app.jobs.parse_career_arc import parse_career_arc_job
from app.jobs.sync_opportunities import cron_job as sync_opportunities_cron
from app.jobs.sync_opportunities import sync_opportunities
from app.jobs.sync_ratings import sync_ratings
from app.jobs.timeouts import (
    CAREER_ARC_PARSE_TIMEOUT_SECONDS,
    JOB_TIMEOUT_SECONDS,
    OUTREACH_DRAFT_TIMEOUT_SECONDS,
)
from app.services.research_jobs import complete_company_research


def _observe_job(job):
    """Report an unhandled ARQ job error, then preserve ARQ retry semantics."""

    @wraps(job)
    async def observed(ctx: dict[str, Any], *args: Any, **kwargs: Any) -> Any:
        try:
            return await job(ctx, *args, **kwargs)
        except Exception as exc:
            capture_exception(exc)
            raise

    return observed


def _observe_cron(job):
    job.coroutine = _observe_job(job.coroutine)
    return job


async def _on_startup(_: dict[str, Any]) -> None:
    # ARQ is a separate process from FastAPI, so application lifespan hooks
    # never initialize its error reporting.
    init_observability()


class WorkerSettings:
    functions = [
        _observe_job(match_companies),
        _observe_job(complete_company_research),
        _observe_job(sync_opportunities),
        # No kept result: the same job id must be free for the next rating.
        func(_observe_job(sync_ratings), keep_result=0),
        func(_observe_job(draft_outreach_job), timeout=OUTREACH_DRAFT_TIMEOUT_SECONDS),
        func(_observe_job(parse_career_arc_job), timeout=CAREER_ARC_PARSE_TIMEOUT_SECONDS),
    ]
    cron_jobs = [_observe_cron(sync_opportunities_cron()), _observe_cron(expire_stale_runs_cron())]
    on_startup = _on_startup
    redis_settings = RedisSettings.from_dsn(settings.redis_url)
    queue_name = settings.arq_queue_name
    health_check_interval = 60
    # An admin cancelling a run aborts its job; arq ignores aborts without this.
    allow_abort_jobs = True
    job_timeout = JOB_TIMEOUT_SECONDS
