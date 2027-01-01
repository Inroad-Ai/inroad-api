"""arq worker entrypoint: `arq app.jobs.worker.WorkerSettings`. Runs as its
own process alongside the FastAPI app - not started by it."""

from __future__ import annotations

from datetime import UTC
from typing import Any

from arq import func
from arq.connections import RedisSettings

from app.admin_panel import job_runs as admin_job_runs
from app.core.arq_pool import shutdown_arq_pool, startup_arq_pool
from app.core.settings import settings
from app.jobs import scheduled
from app.jobs.agents_daily_review import cron_job as agents_daily_review_cron
from app.jobs.check_replies import check_user_replies_job
from app.jobs.check_replies import cron_job as check_replies_cron
from app.jobs.dispatch_pending_runs import cron_job as dispatch_pending_runs_cron
from app.jobs.draft_outreach import draft_outreach_job
from app.jobs.expire_stale_runs import cron_job as expire_stale_runs_cron
from app.jobs.founder_emails import cron_job as founder_emails_cron
from app.jobs.founder_scheduled_searches import cron_job as founder_scheduled_searches_cron
from app.jobs.onboarding_lookup import onboarding_lookup_job
from app.jobs.parse_career_arc import parse_career_arc_job
from app.jobs.profile_lookup import profile_lookup_job
from app.jobs.rescore_matches import rescore_matches
from app.jobs.research_agent_matches import (
    TIMEOUT_SECONDS as RESEARCH_AGENT_MATCHES_TIMEOUT_SECONDS,
)
from app.jobs.research_agent_matches import research_agent_matches
from app.jobs.run_routines import cron_job as run_routines_cron
from app.jobs.send_founder_replies import cron_job as send_founder_replies_cron
from app.jobs.send_founder_replies import send_founder_reply_job
from app.jobs.send_scheduled import SEND_TIMEOUT, send_user_due_job
from app.jobs.send_scheduled import cron_job as send_scheduled_cron
from app.jobs.sync_opportunities import cron_job as sync_opportunities_cron
from app.jobs.sync_opportunities import sync_opportunities
from app.jobs.sync_ratings import sync_ratings
from app.jobs.timeouts import (
    CAREER_ARC_PARSE_TIMEOUT_SECONDS,
    JOB_TIMEOUT_SECONDS,
    ONBOARDING_LOOKUP_JOB_TIMEOUT_SECONDS,
    OUTREACH_DRAFT_TIMEOUT_SECONDS,
    PROFILE_LOOKUP_JOB_TIMEOUT_SECONDS,
)
from app.journeys.loader import worker_functions
from app.pipelines.industry_explore.jobs.copy_industries import copy_industries
from app.pipelines.industry_explore.jobs.copy_industries import cron_job as copy_industries_cron
from app.services.research_jobs import complete_company_research


async def _on_startup(ctx: dict[str, Any]) -> None:
    # Jobs and crons that queue work (the pending-runs dispatcher above all) use the shared pool.
    await startup_arq_pool()
    ctx["scheduled_service"] = "inroad-api"
    ctx["scheduled_queue"] = settings.arq_queue_name
    await scheduled.startup(ctx, WorkerSettings.schedule_catalog)


async def _on_shutdown(ctx: dict[str, Any]) -> None:
    await shutdown_arq_pool()


class WorkerSettings:
    # Cron hours are UTC (INROAD_AGENTS_DAILY_REVIEW_HOUR_UTC); arq otherwise uses the system zone.
    timezone = UTC
    functions = [
        complete_company_research,
        sync_opportunities,
        # No kept result: the same job id must be free for the next rating.
        func(sync_ratings, keep_result=0),
        # No kept result: the same job id must be free for the next profile edit.
        func(rescore_matches, keep_result=0),
        func(draft_outreach_job, timeout=OUTREACH_DRAFT_TIMEOUT_SECONDS),
        func(onboarding_lookup_job, timeout=ONBOARDING_LOOKUP_JOB_TIMEOUT_SECONDS),
        func(profile_lookup_job, timeout=PROFILE_LOOKUP_JOB_TIMEOUT_SECONDS),
        func(parse_career_arc_job, timeout=CAREER_ARC_PARSE_TIMEOUT_SECONDS),
        func(research_agent_matches, timeout=RESEARCH_AGENT_MATCHES_TIMEOUT_SECONDS),
        # Never retried: an email that may have gone out must not go twice. No kept
        # result: the same job id must be free for the next minute.
        func(send_user_due_job, timeout=SEND_TIMEOUT, max_tries=1, keep_result=0),
        func(send_founder_reply_job, timeout=SEND_TIMEOUT, max_tries=1, keep_result=0),
        func(check_user_replies_job, timeout=300),
        copy_industries,
        *worker_functions(),
    ]
    cron_jobs = [
        sync_opportunities_cron(),
        expire_stale_runs_cron(),
        dispatch_pending_runs_cron(),
        agents_daily_review_cron(),
        check_replies_cron(),
        send_scheduled_cron(),
        send_founder_replies_cron(),
        run_routines_cron(),
        founder_scheduled_searches_cron(),
        founder_emails_cron(),
        # Explore: copies published industries; off unless INROAD_EXPLORE_COPY_ENABLED.
        copy_industries_cron(),
    ]
    redis_settings = RedisSettings.from_dsn(settings.redis_url)
    queue_name = settings.arq_queue_name
    job_timeout = JOB_TIMEOUT_SECONDS
    health_check_interval = 60
    on_startup = _on_startup
    on_shutdown = _on_shutdown
    # One job_runs row per job try, for the admin panel.
    on_job_start = admin_job_runs.on_job_start
    after_job_end = admin_job_runs.after_job_end


WorkerSettings.schedule_catalog = scheduled.configure(
    WorkerSettings.cron_jobs,
    service="inroad-api",
    queue=settings.arq_queue_name,
    settings=settings,
    default_timeout=JOB_TIMEOUT_SECONDS,
    flags={
        "agents_daily_review": "agents_daily_review_enabled",
        "copy_industries": "explore_copy_enabled",
        "founder_emails": "founder_email_enabled",
    },
    descriptions={
        "sync_opportunities": (
            "Sync opportunities",
            "Copy opportunity matches for people who opted in.",
        ),
        "expire_stale_runs": (
            "Recover unfinished runs",
            "Stop expired runs and remove expired onboarding records.",
        ),
        "dispatch_pending_runs": (
            "Start waiting runs",
            "Start goal runs when a person has a free work slot.",
        ),
        "agents_daily_review": (
            "Daily agent review",
            "Ask agents to review each eligible person's active work.",
        ),
        "check_replies": (
            "Check email replies",
            "Queue mailbox checks for replies to sent messages.",
        ),
        "send_scheduled": (
            "Send scheduled outreach",
            "Queue approved outreach messages whose send time has arrived.",
        ),
        "send_founder_replies": (
            "Send scheduled founder replies",
            "Queue founder replies whose send time has arrived.",
        ),
        "run_routines": (
            "Start nightly routines",
            "Start opted-in routines at each person's chosen hour.",
        ),
        "founder_scheduled_searches": (
            "Start founder searches",
            "Start founder customer searches at their saved daily or weekly time.",
        ),
        "founder_emails": (
            "Send founder summaries",
            "Send enabled founder morning summaries once per local day.",
        ),
        "copy_industries": (
            "Copy published industries",
            "Copy newly published industry information from sourcing.",
        ),
    },
)

for _scheduled_entry in WorkerSettings.schedule_catalog:
    _scheduled_entry.tracking = "job_runs"
