from __future__ import annotations

from datetime import UTC, datetime, timedelta

from app.db.admin import health_samples
from app.db.session import async_session_factory


async def prune_health_samples(_: dict) -> int:
    async with async_session_factory() as db:
        count = await health_samples.prune_before(db, before=datetime.now(UTC) - timedelta(days=30))
        await db.commit()
        return count
