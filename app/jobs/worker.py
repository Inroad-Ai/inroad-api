"""arq worker entrypoint: `arq app.jobs.worker.WorkerSettings`. Runs as its
own process alongside the FastAPI app - not started by it."""

from __future__ import annotations

from arq.connections import RedisSettings

from app.core.settings import settings
from app.jobs.match_companies import match_companies


class WorkerSettings:
    functions = [match_companies]
    redis_settings = RedisSettings.from_dsn(settings.redis_url)
