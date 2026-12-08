"""arq worker entrypoint: `arq app.jobs.worker.WorkerSettings`. Runs as its
own process alongside the FastAPI app - not started by it."""

from __future__ import annotations

from arq import func
from arq.connections import RedisSettings

from app.core.settings import settings
from app.jobs.chip_live_search import chip_live_search_job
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


class WorkerSettings:
    functions = [
        match_companies,
        chip_live_search_job,
        complete_company_research,
        sync_opportunities,
        # No kept result: the same job id must be free for the next rating.
        func(sync_ratings, keep_result=0),
        func(draft_outreach_job, timeout=OUTREACH_DRAFT_TIMEOUT_SECONDS),
        func(parse_career_arc_job, timeout=CAREER_ARC_PARSE_TIMEOUT_SECONDS),
    ]
    cron_jobs = [sync_opportunities_cron(), expire_stale_runs_cron()]
    redis_settings = RedisSettings.from_dsn(settings.redis_url)
    queue_name = settings.arq_queue_name
    job_timeout = JOB_TIMEOUT_SECONDS
