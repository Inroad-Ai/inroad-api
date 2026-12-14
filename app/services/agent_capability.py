"""Capabilities for inroad-agents: a random token bound to one user, minted
when a person starts an Ask turn or a run is handed off, and required on every
/internal/v1 call for that user. A valid service token alone acts for nobody."""

from __future__ import annotations

import secrets
from typing import Any, Protocol
from uuid import UUID

from app.core.arq_pool import get_arq_pool

_PREFIX = "agents:cap:"
TURN_TTL_SECONDS = 30 * 60


class _Store(Protocol):
    async def set(self, key: str, value: str, ex: int) -> Any: ...
    async def get(self, key: str) -> Any: ...


_override: _Store | None = None  # tests only


def _store() -> _Store:
    return _override if _override is not None else get_arq_pool()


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
