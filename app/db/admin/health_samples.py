"""Database-only helpers for bounded service-health history."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.service_health_sample import ServiceHealthSample


async def add(
    db: AsyncSession,
    *,
    service: str,
    status: str,
    latency_ms: int | None,
    details: dict,
) -> ServiceHealthSample:
    row = ServiceHealthSample(
        service=service, status=status, latency_ms=latency_ms, details=details
    )
    db.add(row)
    await db.flush()
    return row


async def latest(db: AsyncSession) -> list[ServiceHealthSample]:
    newest = (
        select(
            ServiceHealthSample.service,
            func.max(ServiceHealthSample.checked_at).label("checked_at"),
        )
        .group_by(ServiceHealthSample.service)
        .subquery()
    )
    return list(
        (
            await db.execute(
                select(ServiceHealthSample)
                .join(
                    newest,
                    (ServiceHealthSample.service == newest.c.service)
                    & (ServiceHealthSample.checked_at == newest.c.checked_at),
                )
                .order_by(ServiceHealthSample.service)
            )
        ).scalars()
    )


async def history(db: AsyncSession, *, service: str, after: datetime) -> list[ServiceHealthSample]:
    return list(
        (
            await db.execute(
                select(ServiceHealthSample)
                .where(
                    ServiceHealthSample.service == service, ServiceHealthSample.checked_at >= after
                )
                .order_by(ServiceHealthSample.checked_at)
            )
        ).scalars()
    )


async def prune_before(db: AsyncSession, *, before: datetime) -> int:
    result = await db.execute(
        delete(ServiceHealthSample).where(ServiceHealthSample.checked_at < before)
    )
    return int(result.rowcount or 0)
