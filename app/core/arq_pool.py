"""One shared arq Redis pool, same lazy-singleton shape as
utils/http_client.py's httpx client - routers enqueue jobs through this,
never construct their own connection."""

from __future__ import annotations

from arq import ArqRedis, create_pool
from arq.connections import RedisSettings

from app.core.settings import settings

_pool: ArqRedis | None = None


async def startup_arq_pool() -> None:
    global _pool
    _pool = await create_pool(
        RedisSettings.from_dsn(settings.redis_url), default_queue_name=settings.arq_queue_name
    )


async def shutdown_arq_pool() -> None:
    global _pool
    if _pool is not None:
        await _pool.aclose()
    _pool = None


def get_arq_pool() -> ArqRedis:
    if _pool is None:
        raise RuntimeError("arq pool not started - startup_arq_pool() must run first")
    return _pool
