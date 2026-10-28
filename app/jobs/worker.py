"""arq worker entrypoint: `arq app.jobs.worker.WorkerSettings`. Runs as its
own process alongside the FastAPI app - not started by it."""

from __future__ import annotations

from arq.connections import RedisSettings

from app.core.settings import settings
from app.jobs.draft_outreach import draft_outreach_job
from app.jobs.match_companies import match_companies
from app.jobs.sync_opportunities import cron_job as sync_opportunities_cron
from app.jobs.sync_opportunities import sync_opportunities
from app.services.research_jobs import complete_company_research
from app.services.sourcing_research import COLLECTION_TIMEOUT_SECONDS

# arq's default (300 s) is shorter than one research wait; a job it kills
# leaves the user's stream waiting with no terminal event. Room for discovery,
# the research wait, signals/people collection and the save.
JOB_TIMEOUT_SECONDS = int(
    settings.sourcing_discovery_timeout_seconds
    + settings.sourcing_research_timeout_seconds
    + COLLECTION_TIMEOUT_SECONDS
    + 300
)


class WorkerSettings:
    functions = [
        match_companies,
        complete_company_research,
        sync_opportunities,
        draft_outreach_job,
    ]
    cron_jobs = [sync_opportunities_cron()]
    redis_settings = RedisSettings.from_dsn(settings.redis_url)
    queue_name = settings.arq_queue_name
    job_timeout = JOB_TIMEOUT_SECONDS
