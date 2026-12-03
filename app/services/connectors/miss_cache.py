"""Lookups every connected provider answered "nothing" for, remembered in
Redis so a restart or a second worker does not ask (and spend) again. Falls
back to an in-process cache when Redis cannot be reached."""

from __future__ import annotations

import hashlib
import logging

from redis.exceptions import RedisError

from app.core.arq_pool import get_arq_pool
from app.core.config import settings
from app.db.cache import TTLCache

logger = logging.getLogger(__name__)

_KEY_PREFIX = "inroad:enrich-miss"


class MissCache:
    def __init__(self) -> None:
        self._local = TTLCache(ttl_seconds=settings.contact_enrichment_miss_ttl_seconds)

    def clear(self) -> None:
        self._local.clear()

    @staticmethod
    def _redis_key(key: str) -> str:
        # Hashed so Redis never holds a person's name next to a domain.
        return f"{_KEY_PREFIX}:{hashlib.sha256(key.encode()).hexdigest()[:32]}"

    async def has(self, key: str) -> bool:
        if key in self._local:
            return True
        try:
            return bool(await get_arq_pool().exists(self._redis_key(key)))
        except (RuntimeError, RedisError, OSError):
            return False

    async def add(self, key: str) -> None:
        self._local.set(key, True)
        try:
            ttl = max(1, int(settings.contact_enrichment_miss_ttl_seconds))
            await get_arq_pool().set(self._redis_key(key), 1, ex=ttl)
        except (RuntimeError, RedisError, OSError) as exc:
            logger.warning("enrichment miss not stored in redis: %s", type(exc).__name__)
