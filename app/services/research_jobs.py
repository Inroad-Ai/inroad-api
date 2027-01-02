"""Durable sourcing-backed research: the API worker waits on sourcing and
saves, appending progress to a per-user Redis list that any stream (or a
reconnect after an API restart) replays to its terminal event. Design:
inroad-docs docs/architecture/services/sourcing.md."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from arq.constants import job_key_prefix, result_key_prefix
from arq.jobs import Job, JobStatus

from app.billing import credits
from app.core.settings import settings
from app.db.session import async_session_factory
from app.services import companies as companies_service
from app.services.sourcing_research import request_id_for, research_via_sourcing

logger = logging.getLogger(__name__)

JOB_NAME = "complete_company_research"
EVENTS_TTL_SECONDS = 2 * 3600
TERMINAL = frozenset({"complete", "error"})
# A stream with no job behind it and no events (the job's result already
# expired, say) gives up after this instead of waiting forever.
_ORPHAN_SECONDS = 30.0
# Companies remembered per goal, for the page that lists running work.
_RECENT = 20
_FAILED = {"type": "error", "message": "Research could not complete."}


@dataclass(frozen=True)
class ResearchTicket:
    user_id: UUID
    goal_id: UUID
    domain: str
    request_id: str
    created: bool

    @property
    def events_key(self) -> str:
        return events_key(self.user_id, self.goal_id, self.domain, self.request_id)


def events_key(user_id: UUID, goal_id: UUID, domain: str, request_id: str) -> str:
    return f"inroad:research:events:{user_id}:{goal_id}:{domain}:{request_id}"


def state_key(user_id: UUID, goal_id: UUID, domain: str) -> str:
    return f"inroad:research:state:{user_id}:{goal_id}:{domain}"


def recent_key(user_id: UUID, goal_id: UUID) -> str:
    return f"inroad:research:recent:{user_id}:{goal_id}"


def job_id(user_id: UUID, goal_id: UUID, domain: str, request_id: str) -> str:
    return f"research:{user_id}:{goal_id}:{domain}:{request_id}"


async def start(
    redis: Any, *, user_id: UUID, goal_id: UUID, domain: str, refresh: bool = False
) -> ResearchTicket:
    """Enqueues the job, or attaches to the one already running or finished
    for this user, domain and sourcing request id."""
    # The request id comes from a clock bucket; a reconnect that crosses a
    # bucket boundary must reattach to the active job, not start another.
    current = await status(redis, user_id=user_id, goal_id=goal_id, domain=domain) or {}
    active = current.get("request_id", "")
    if (
        current.get("status") in ("queued", "running")
        and active
        and ((":refresh:" in active) == refresh)
    ):
        request_id = active
    else:
        request_id = request_id_for(domain, refresh=refresh)
    ref = job_id(user_id, goal_id, domain, request_id)
    job = None
    # The queue would refuse a job that is waiting, running or has just finished: attach to it.
    if not await redis.exists(job_key_prefix + ref, result_key_prefix + ref):
        charged = await credits.charge_now(user_id, "company_research", ref)
        try:
            # None here means the same request, sent twice at once, queued it first. This charge
            # is the one that pays for it, so it is kept.
            job = await redis.enqueue_job(
                JOB_NAME, str(user_id), str(goal_id), domain, request_id, refresh, _job_id=ref
            )
        except Exception:
            if charged:
                await credits.give_back_now(user_id, ref)
            raise
    if job is not None:
        # A fresh hash: the previous run's company_id and sourcing_run_id are not this one's.
        with contextlib.suppress(Exception):
            await redis.delete(state_key(user_id, goal_id, domain))
        await _set_state(
            redis,
            user_id,
            goal_id,
            domain,
            request_id=request_id,
            status="queued",
            started_at=_now(),
        )
        await _remember(redis, user_id, goal_id, domain)
    return ResearchTicket(
        user_id=user_id,
        goal_id=goal_id,
        domain=domain,
        request_id=request_id,
        created=job is not None,
    )


async def follow(
    redis: Any, ticket: ResearchTicket, *, poll: float = 0.5, keepalive: float = 10.0
) -> AsyncIterator[dict[str, Any] | None]:
    """Yields every event from the start of the log, then new ones as the
    job writes them, until a terminal event. Yields None as a keep-alive."""
    index = 0
    started = last = time.monotonic()
    deadline = started + settings.sourcing_research_timeout_seconds + 300
    while True:
        raw = await redis.lrange(ticket.events_key, index, -1)
        for item in raw:
            index += 1
            event = json.loads(item)
            yield event
            if event.get("type") in TERMINAL:
                return
        now = time.monotonic()
        if raw:
            last = now
        elif index == 0 and not ticket.created and now - started > _ORPHAN_SECONDS:
            job = Job(
                job_id(ticket.user_id, ticket.goal_id, ticket.domain, ticket.request_id), redis
            )
            if await job.status() is JobStatus.not_found:
                yield _FAILED
                return
            started = now  # still queued behind other work: keep waiting
        if now > deadline:
            yield _FAILED
            return
        if now - last >= keepalive:
            last = now
            yield None
        await asyncio.sleep(poll)


async def status(redis: Any, *, user_id: UUID, goal_id: UUID, domain: str) -> dict[str, str] | None:
    """This user's latest research of the domain, from any API process."""
    raw = await redis.hgetall(state_key(user_id, goal_id, domain))
    if not raw:
        return None
    return {_text(k): _text(v) for k, v in raw.items()}


async def recent(redis: Any, *, user_id: UUID, goal_id: UUID) -> list[tuple[str, dict[str, str]]]:
    """The companies this goal had read in the last two hours, newest first, each
    with its state."""
    domains = await redis.zrevrange(recent_key(user_id, goal_id), 0, _RECENT - 1)
    found = []
    for domain in map(_text, domains):
        state = await status(redis, user_id=user_id, goal_id=goal_id, domain=domain)
        if state:
            found.append((domain, state))
    return found


class _EventLog:
    """Sync `emit` (the research progress callback is sync) in front of an
    ordered async writer."""

    def __init__(self, redis: Any, key: str) -> None:
        self._redis = redis
        self._key = key
        self._queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
        self._writer = asyncio.create_task(self._write())

    def emit(self, event: dict[str, Any]) -> None:
        self._queue.put_nowait(event)

    async def _write(self) -> None:
        while (event := await self._queue.get()) is not None:
            with contextlib.suppress(Exception):  # progress must never fail research
                await self._redis.rpush(self._key, json.dumps(event))
                await self._redis.expire(self._key, EVENTS_TTL_SECONDS)

    async def close(self) -> None:
        self._queue.put_nowait(None)
        await self._writer


async def complete_company_research(
    ctx: dict[str, Any],
    user_id: str,
    goal_id: str,
    domain: str,
    request_id: str,
    refresh: bool = False,
) -> str | None:
    """arq job. Research through sourcing (idempotent per request id, so a
    redelivered job reattaches to the same sourcing run), the caller's own
    enrichment overlay, the save. Returns the company id."""
    redis = ctx["redis"]
    owner = UUID(user_id)
    goal = UUID(goal_id)
    log = _EventLog(redis, events_key(owner, goal, domain, request_id))
    log.emit({"type": "phase", "phase": "gathering"})

    async def record_run(run_id: str) -> None:
        await _set_state(redis, owner, goal, domain, sourcing_run_id=run_id, status="running")

    try:
        dossier = await research_via_sourcing(
            domain,
            on_progress=log.emit,
            refresh=refresh,
            request_id=request_id,
            on_run=record_run,
        )
        async with async_session_factory() as db:
            log.emit({"type": "phase", "phase": "saving"})
            company = await companies_service.save_research_result(
                db, user_id=owner, dossier=dossier, goal_id=goal
            )
        await _set_state(redis, owner, goal, domain, status="complete", company_id=str(company.id))
        log.emit({"type": "complete", "company_id": str(company.id)})
        return str(company.id)
    except Exception:  # noqa: BLE001 - recorded as a terminal event, not retried blindly
        logger.exception("research job failed for %s", domain)
        await credits.give_back_now(owner, job_id(owner, goal, domain, request_id))
        await _set_state(redis, owner, goal, domain, status="failed")
        log.emit(_FAILED)
        return None
    except asyncio.CancelledError:
        # arq's job timeout or a worker shutdown: the stream still gets an end.
        logger.warning("research job cancelled for %s", domain)
        await credits.give_back_now(owner, job_id(owner, goal, domain, request_id))
        await _set_state(redis, owner, goal, domain, status="failed")
        log.emit(_FAILED)
        raise
    finally:
        await log.close()


async def _remember(redis: Any, user_id: UUID, goal_id: UUID, domain: str) -> None:
    key = recent_key(user_id, goal_id)
    with contextlib.suppress(Exception):  # a list for the page: never stops the research
        await redis.zadd(key, {domain: time.time()})
        await redis.zremrangebyrank(key, 0, -_RECENT - 1)
        await redis.expire(key, EVENTS_TTL_SECONDS)


def _now() -> str:
    return datetime.now(UTC).isoformat()


async def _set_state(redis: Any, user_id: UUID, goal_id: UUID, domain: str, **fields: str) -> None:
    key = state_key(user_id, goal_id, domain)
    if fields.get("status") in ("complete", "failed"):
        fields["finished_at"] = _now()
    with contextlib.suppress(Exception):
        await redis.hset(key, mapping=fields)
        await redis.expire(key, EVENTS_TTL_SECONDS)


def _text(value: Any) -> str:
    return value.decode() if isinstance(value, bytes) else str(value)
