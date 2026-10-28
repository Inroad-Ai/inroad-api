"""Dedicated arq worker for privileged admin jobs.

It intentionally has its own queue, so exports and future deletion work can
never delay customer research or matching jobs.
"""

from arq.connections import RedisSettings

from app.core.settings import settings


async def admin_worker_ready(_: dict) -> None:
    """Phase 0 queue readiness job.

    arq refuses to start a worker with no registered functions. Keeping one
    side-effect-free function lets local and deployed admin workers prove the
    dedicated queue is healthy before later phases add privileged jobs.
    """


class WorkerSettings:
    functions = [admin_worker_ready]
    cron_jobs: list = []
    redis_settings = RedisSettings.from_dsn(settings.redis_url)
    queue_name = settings.admin_arq_queue_name
