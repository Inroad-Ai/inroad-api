"""Service health, queues and incidents across api, sourcing, intelligence and agents.

State changes are kept in Redis (when a service went bad, when it was last
good, who is responding) so an incident shows its start time, not just "now".
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from arq.constants import health_check_key_suffix, in_progress_key_prefix
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin_panel import db as panel_db
from app.admin_panel import peers
from app.admin_panel.schemas import (
    CountItemAt,
    HealthResponse,
    Incident,
    QueueState,
    ServiceHealth,
)
from app.core.arq_pool import get_arq_pool
from app.core.settings import settings

_STATE_KEY = "inroad:admin:health:{service}"
_IMPACT = {
    "inroad-api": "Users cannot sign in, start runs or send messages.",
    "inroad-sourcing": "Research, matching and live search stop; company data goes stale.",
    "inroad-intelligence": "The opportunity feed stops updating.",
    "inroad-agents": "Agent answers, plans and drafts stop.",
}


async def _queue(redis: Any, service: str, queue: str) -> QueueState:
    try:
        waiting = int(await redis.zcard(queue))
        oldest = await redis.zrange(queue, 0, 0, withscores=True)
        heartbeat = await redis.get(f"{queue}{health_check_key_suffix}")
        in_progress = 0
        async for _ in redis.scan_iter(match=f"{in_progress_key_prefix}*", count=200):
            in_progress += 1
            if in_progress >= 1000:
                break
    except Exception:  # noqa: BLE001 - Redis down is reported as unknown, not zero
        return QueueState(
            service=service,
            queue=queue,
            waiting=None,
            oldest_waiting_seconds=None,
            in_progress=None,
            worker_heartbeat=None,
        )
    now_ms = datetime.now(UTC).timestamp() * 1000
    oldest_seconds = max((now_ms - oldest[0][1]) / 1000, 0) if oldest else None
    return QueueState(
        service=service,
        queue=queue,
        waiting=waiting,
        oldest_waiting_seconds=oldest_seconds,
        in_progress=in_progress,
        worker_heartbeat=heartbeat is not None,
    )


async def _self(db: AsyncSession) -> ServiceHealth:
    now = datetime.now(UTC)
    deps: dict[str, bool] = {}
    try:
        await db.execute(text("SELECT 1"))
        deps["postgres"] = True
    except Exception:  # noqa: BLE001 - reported as a failed dependency
        deps["postgres"] = False
    try:
        redis = get_arq_pool()
        deps["redis"] = bool(await redis.ping())
        deps["worker"] = (
            await redis.get(f"{settings.arq_queue_name}{health_check_key_suffix}")
        ) is not None
    except Exception:  # noqa: BLE001 - reported as a failed dependency
        deps["redis"] = False
        deps["worker"] = False
    state = "ok" if all(deps.values()) else "degraded" if deps.get("postgres") else "unavailable"
    return ServiceHealth(
        service="inroad-api",
        state=state,
        checked_at=now,
        latency_ms=0,
        dependencies=deps,
        detail=None,
    )


async def _peer(service: str) -> tuple[ServiceHealth, dict[str, Any] | None]:
    ready_path = "/ready" if service == "inroad-sourcing" else "/health"
    body, latency, state = await peers.probe(service, ready_path)
    deps = {k: bool(v) for k, v in ((body or {}).get("dependencies") or {}).items()}
    status = (body or {}).get("status")
    if state.state == "not_configured":
        health = "not_configured"
    elif state.state != "ok" or body is None:
        health = "unavailable"
    elif status == "ok" and all(deps.values()):
        health = "ok"
    else:
        health = "degraded"
    admin_status = None
    if service in {"inroad-sourcing", "inroad-intelligence"} and health != "not_configured":
        admin_status, _ = await peers.call(service, "GET", "/admin/v1/status")
    return (
        ServiceHealth(
            service=service,
            state=health,
            checked_at=state.checked_at,
            latency_ms=latency,
            dependencies=deps,
            detail=state.detail,
        ),
        admin_status,
    )


async def _track(redis: Any, item: ServiceHealth) -> Incident | None:
    """Remembers the last good time and the first bad time of each service."""
    key = _STATE_KEY.format(service=item.service)
    now = item.checked_at.isoformat()
    try:
        raw = await redis.get(key)
        saved = json.loads(raw) if raw else {}
        if item.state == "ok":
            saved = {"last_good": now, "bad_since": None, "responder": None}
        elif item.state != "not_configured" and not saved.get("bad_since"):
            saved["bad_since"] = now
        await redis.set(key, json.dumps(saved), ex=30 * 24 * 3600)
    except Exception:  # noqa: BLE001 - incident memory is best effort
        saved = {}
    if item.state in {"ok", "not_configured"}:
        return None
    return Incident(
        service=item.service,
        impact=_IMPACT.get(item.service, "Unknown impact."),
        first_observed=_parse(saved.get("bad_since")),
        last_good=_parse(saved.get("last_good")),
        responder=saved.get("responder"),
    )


def _parse(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


async def set_responder(service: str, responder: str) -> None:
    redis = get_arq_pool()
    key = _STATE_KEY.format(service=service)
    raw = await redis.get(key)
    saved = json.loads(raw) if raw else {}
    saved["responder"] = responder
    await redis.set(key, json.dumps(saved), ex=30 * 24 * 3600)


async def read(db: AsyncSession) -> HealthResponse:
    services = [await _self(db)]
    queues: list[QueueState] = []
    redis = get_arq_pool()
    queues.append(await _queue(redis, "inroad-api", settings.arq_queue_name))
    for service in ("inroad-sourcing", "inroad-intelligence", "inroad-agents"):
        health, admin_status = await _peer(service)
        services.append(health)
        for queue in (admin_status or {}).get("queues", []):
            queues.append(QueueState.model_validate(queue))
    incidents = [incident for item in services if (incident := await _track(redis, item))]
    waiting, oldest = await panel_db.oldest_waiting_run(db)
    now = datetime.now(UTC)
    last = await panel_db.last_success_ever(db)
    last_good = [
        CountItemAt(key=function, label=function.replace("_", " "), at=at)
        for function, at in sorted(last.items())
    ]
    return HealthResponse(
        checked_at=now,
        services=services,
        queues=queues,
        runs_waiting=waiting,
        oldest_waiting_run_seconds=(now - oldest).total_seconds() if oldest else None,
        last_good=last_good,
        incidents=incidents,
    )
