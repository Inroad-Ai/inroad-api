"""Service health reads. They are intentionally not audited."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from arq.constants import health_check_key_suffix
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.arq_pool import get_arq_pool
from app.db.admin import health_samples
from app.models.service_health_sample import ServiceHealthSample
from app.schemas.admin.health import (
    AdminHealthHistory,
    AdminHealthRange,
    AdminHealthSample,
    AdminQueueStatus,
)

_RANGES = {"24h": timedelta(hours=24), "7d": timedelta(days=7), "30d": timedelta(days=30)}


async def latest(db: AsyncSession) -> list[AdminHealthSample]:
    return [_sample(row) for row in await health_samples.latest(db)]


async def history(
    db: AsyncSession, *, service: str, range_: AdminHealthRange
) -> AdminHealthHistory:
    if range_ not in _RANGES:
        raise ValueError("unsupported health range")
    rows = await health_samples.history(
        db, service=service, after=datetime.now(UTC) - _RANGES[range_]
    )
    return AdminHealthHistory(service=service, range=range_, items=[_sample(row) for row in rows])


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


def _sample(row: ServiceHealthSample) -> AdminHealthSample:
    return AdminHealthSample.model_validate(row, from_attributes=True)
