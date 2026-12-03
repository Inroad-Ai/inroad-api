from __future__ import annotations

from datetime import UTC, datetime

from app.db.admin import jobs as jobs_db
from app.db.session import async_session_factory


async def prune_admin_jobs(_: dict | None = None) -> None:
    """Remove expired export artifacts while retaining job status metadata."""
    async with async_session_factory() as db:
        await jobs_db.clear_expired_exports(db, now=datetime.now(UTC))
        await db.commit()
