"""Fixed-window request limits, counted in the shared Redis.

Routers attach `limit_by_ip(...)` or `limit_by_user(...)` as dependencies, or
call `enforce()` directly for a key read from the body (an email address).
Policies live in core/rate_limit_policies.py.
"""

from __future__ import annotations

import hashlib
import logging
import math
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

from fastapi import Depends, Request
from redis.exceptions import RedisError

from app.core.arq_pool import get_arq_pool
from app.core.auth import require_user_id
from app.core.errors import AppError
from app.core.settings import settings

logger = logging.getLogger(__name__)

_KEY_PREFIX = "inroad:rate"


@dataclass(frozen=True)
class RateLimit:
    name: str
    limit: int
    window_seconds: int
    reason: str = "Too many attempts."


class RateLimitStoreUnavailable(Exception):
    pass


class CounterStore(Protocol):
    async def increment(self, key: str, window_seconds: int) -> tuple[int, int]:
        """Counts one hit; returns (hits in the current window, seconds left in it)."""
        ...

    async def peek(self, keys: list[str]) -> list[tuple[int, int]]:
        """(hits, seconds left) for each key, counting nothing. (0, 0) without a window."""
        ...


class RedisCounterStore:
    async def increment(self, key: str, window_seconds: int) -> tuple[int, int]:
        try:
            redis = get_arq_pool()
        except RuntimeError as exc:
            raise RateLimitStoreUnavailable("arq pool not started") from exc
        try:
            # SET NX starts the window with its expiry; INCR keeps that TTL,
            # so the window never slides forward on later hits.
            async with redis.pipeline(transaction=True) as pipe:
                pipe.set(key, 0, ex=window_seconds, nx=True)
                pipe.incr(key)
                pipe.ttl(key)
                _, count, ttl = await pipe.execute()
        except (RedisError, OSError) as exc:
            raise RateLimitStoreUnavailable(str(exc)) from exc
        return int(count), int(ttl) if ttl and ttl > 0 else window_seconds

    async def peek(self, keys: list[str]) -> list[tuple[int, int]]:
        try:
            redis = get_arq_pool()
        except RuntimeError as exc:
            raise RateLimitStoreUnavailable("arq pool not started") from exc
        try:
            async with redis.pipeline(transaction=False) as pipe:
                for key in keys:
                    pipe.get(key)
                    pipe.ttl(key)
                read = await pipe.execute()
        except (RedisError, OSError) as exc:
            raise RateLimitStoreUnavailable(str(exc)) from exc
        return [
            (int(hits or 0), max(int(ttl or 0), 0))
            for hits, ttl in zip(read[::2], read[1::2], strict=True)
        ]


store: CounterStore = RedisCounterStore()


def _key(limit: RateLimit, identity: str) -> str:
    # Hashed so Redis never holds a plain email address or IP.
    digest = hashlib.sha256(identity.encode()).hexdigest()[:32]
    return f"{_KEY_PREFIX}:{limit.name}:{digest}"


def _wait_message(seconds: int, reason: str = "Too many attempts.") -> str:
    if seconds < 60:
        return f"{reason} Try again in a minute."
    minutes = math.ceil(seconds / 60)
    if minutes > 60:
        return f"{reason} Try again in {math.ceil(minutes / 60)} hours."
    unit = "minute" if minutes == 1 else "minutes"
    return f"{reason} Try again in {minutes} {unit}."


def _refusal(limit: RateLimit, retry_after: int) -> AppError:
    logger.info("rate limited", extra={"extra_fields": {"limit": limit.name}})
    return AppError(
        "rate_limited",
        _wait_message(retry_after, limit.reason),
        status_code=429,
        details={"retry_after_seconds": retry_after},
        headers={"Retry-After": str(retry_after)},
    )


async def enforce(limit: RateLimit, identity: str) -> None:
    if not settings.rate_limit_enabled:
        return
    try:
        count, retry_after = await store.increment(_key(limit, identity), limit.window_seconds)
    except RateLimitStoreUnavailable:
        # Fails open: a Redis outage must not lock every user out of login.
        # Queued work (research, matching, drafting) needs Redis anyway.
        logger.warning(
            "rate limit store unavailable, allowing request",
            extra={"extra_fields": {"limit": limit.name}},
        )
        return
    if count > limit.limit:
        raise _refusal(limit, retry_after)


async def refuse_if_spent(limit: RateLimit, identity: str) -> None:
    """Refuses without counting, so paid work does not start for a caller with
    nothing left. `enforce` after the work is what counts it."""
    if not settings.rate_limit_enabled:
        return
    try:
        [(count, retry_after)] = await store.peek([_key(limit, identity)])
    except RateLimitStoreUnavailable:
        return  # fails open, like enforce
    if count >= limit.limit:
        raise _refusal(limit, retry_after)


async def used(limits: list[RateLimit], identity: str) -> list[tuple[int, int]]:
    """How much of each limit is spent, and the seconds until it starts again."""
    return await store.peek([_key(limit, identity) for limit in limits])


def client_ip(request: Request) -> str:
    """The caller's address. Behind N trusted proxies each appends the address
    it saw to X-Forwarded-For, so the Nth entry from the right is the client;
    anything further left was written by the client and can't be trusted."""
    hops = settings.trusted_proxy_hops
    if hops > 0:
        forwarded = [
            part.strip()
            for part in request.headers.get("x-forwarded-for", "").split(",")
            if part.strip()
        ]
        if len(forwarded) >= hops:
            return forwarded[-hops]
    return request.client.host if request.client else "unknown"


def normalized_email(email: str) -> str:
    return email.strip().lower()


def limit_by_ip(*limits: RateLimit) -> Callable[[Request], Awaitable[None]]:
    async def dependency(request: Request) -> None:
        ip = client_ip(request)
        for limit in limits:
            await enforce(limit, ip)

    return dependency


def limit_by_user(*limits: RateLimit) -> Callable[..., Awaitable[None]]:
    async def dependency(user_id: UUID = Depends(require_user_id)) -> None:
        for limit in limits:
            await enforce(limit, str(user_id))

    return dependency
