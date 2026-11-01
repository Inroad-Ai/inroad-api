from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.db.admin import health_samples
from app.models.service_health_sample import ServiceHealthSample
from app.services.admin import health as health_service


@pytest.mark.asyncio
async def test_health_history_latest_and_retention_are_bounded(db_session):
    old = ServiceHealthSample(
        checked_at=datetime.now(UTC) - timedelta(days=31),
        service="inroad-api",
        status="ok",
        latency_ms=10,
        details={"queue_depth": 0},
    )
    db_session.add(old)
    await health_samples.add(
        db_session,
        service="inroad-api",
        status="degraded",
        latency_ms=42,
        details={"dependencies": {"worker": False}, "queue_depth": 3},
    )
    await db_session.flush()

    latest = await health_service.latest(db_session)
    assert {(sample.service, sample.status, sample.latency_ms) for sample in latest} == {
        ("inroad-api", "degraded", 42),
    }

    history = await health_service.history(db_session, service="inroad-api", range_="24h")
    assert len(history.items) == 1
    assert history.items[0].details["queue_depth"] == 3

    pruned = await health_samples.prune_before(
        db_session, before=datetime.now(UTC) - timedelta(days=30)
    )
    assert pruned == 1
