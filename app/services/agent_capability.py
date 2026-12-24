"""Capabilities for inroad-agents: a random token bound to one user, minted
when a person starts an Ask turn or a run is handed off, and required on every
/internal/v1 call for that user. A valid service token alone acts for nobody."""

from __future__ import annotations

import secrets
from typing import Any, Protocol
from uuid import UUID

from redis.asyncio import Redis

from app.core.settings import settings

_PREFIX = "agents:cap:"
TURN_TTL_SECONDS = 30 * 60
# Long work (a project, or one started from an Ask approval): research alone can take 45 minutes.
LONG_WORK_TTL_SECONDS = 3 * 60 * 60
# One run by agents (a hand-off or a day's review): longer than its 25 minute plan limit.
AGENT_RUN_TTL_SECONDS = 35 * 60


class _Store(Protocol):
    async def set(self, key: str, value: str, ex: int) -> Any: ...
    async def get(self, key: str) -> Any: ...


_override: _Store | None = None  # tests only
# Its own client: the API process has an arq pool but the API worker does not,
# and hand-offs mint from the worker.
_client: Redis | None = None


def _store() -> _Store:
    global _client
    if _override is not None:
        return _override
    if _client is None:
        _client = Redis.from_url(settings.redis_url)
    return _client


async def mint(user_id: UUID, *, ttl_seconds: int = TURN_TTL_SECONDS) -> str:
    token = secrets.token_urlsafe(32)
    await _store().set(_PREFIX + token, str(user_id), ex=ttl_seconds)
    return token


async def allows(token: str | None, user_id: UUID) -> bool:
    if not token or len(token) > 100:
        return False
    owner = await _store().get(_PREFIX + token)
    if isinstance(owner, bytes):
        owner = owner.decode()
    return owner == str(user_id)
