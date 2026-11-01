"""Phase 3 health reads and polling. Health reads are intentionally not audited."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from arq.constants import health_check_key_suffix
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.arq_pool import get_arq_pool
from app.db.admin import health_samples
from app.schemas.admin.health import AdminHealthHistory, AdminHealthSample, AdminQueueStatus

_RANGES = {"24h": timedelta(hours=24), "7d": timedelta(days=7), "30d": timedelta(days=30)}


async def latest(db: AsyncSession) -> list[AdminHealthSample]:
    return [_sample(row) for row in await health_samples.latest(db)]


async def history(db: AsyncSession, *, service: str, range_: str) -> AdminHealthHistory:
    if range_ not in _RANGES:
        raise ValueError("unsupported health range")
    rows = await health_samples.history(
        db, service=service, after=datetime.now(UTC) - _RANGES[range_]
    )
    return AdminHealthHistory(service=service, range=range_, items=[_sample(row) for row in rows])  # type: ignore[arg-type]


async def queues(names: list[str]) -> list[AdminQueueStatus]:
    redis = get_arq_pool()
    result: list[AdminQueueStatus] = []
    for name in names:
        health = await redis.get(f"{name}{health_check_key_suffix}")
        result.append(
            AdminQueueStatus(
                queue=name,
                depth=int(await redis.zcard(name)),
                worker_healthy=health is not None,
                health_check=health.decode() if isinstance(health, bytes) else health,
            )
        )
    return result


def _sample(row: object) -> AdminHealthSample:
    return AdminHealthSample(
        checked_at=row.checked_at,
        service=row.service,
        status=row.status,
        latency_ms=row.latency_ms,
        details=row.details,  # type: ignore[attr-defined]
    )
