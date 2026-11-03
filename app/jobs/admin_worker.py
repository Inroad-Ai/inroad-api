"""Dedicated arq worker for privileged admin jobs.

It intentionally has its own queue, so exports and future deletion work can
never delay customer research or matching jobs.
"""

from arq import cron
from arq.connections import RedisSettings

from app.core.settings import settings
from app.jobs.admin_poll_service_health import poll_service_health
from app.jobs.admin_prune_health_samples import prune_health_samples
from app.jobs.admin_prune_jobs import prune_admin_jobs
from app.services.admin.jobs import process_admin_job, recover_stale_admin_jobs


async def admin_worker_ready(_: dict) -> None:
    """Phase 0 queue readiness job.

    arq refuses to start a worker with no registered functions. Keeping one
    side-effect-free function lets local and deployed admin workers prove the
    dedicated queue is healthy before later phases add privileged jobs.
    """


class WorkerSettings:
    functions = [
        admin_worker_ready,
        poll_service_health,
        prune_health_samples,
        prune_admin_jobs,
        recover_stale_admin_jobs,
        process_admin_job,
    ]
    cron_jobs = [
        cron(poll_service_health, second={0}, run_at_startup=False, unique=True),
        cron(prune_health_samples, hour={3}, minute={15}, run_at_startup=False, unique=True),
        # Export artifacts expire after one hour; prune every minute so data
        # is not retained until a once-daily maintenance window.
        cron(prune_admin_jobs, second={30}, run_at_startup=False, unique=True),
        # Recover a job whose worker died after an idempotent peer call but
        # before its API transaction committed.
        cron(recover_stale_admin_jobs, second={15}, run_at_startup=False, unique=True),
    ]
    redis_settings = RedisSettings.from_dsn(settings.redis_url)
    queue_name = settings.admin_arq_queue_name
    health_check_interval = 60
