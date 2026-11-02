from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import update

from app.db.session import async_session_factory
from app.models.admin_job import AdminJob


async def prune_admin_jobs(_: dict | None = None) -> None:
    """Remove expired export artifacts while retaining job status metadata."""
    async with async_session_factory() as db:
        await db.execute(
            update(AdminJob)
            .where(
                AdminJob.kind == "export",
                AdminJob.expires_at < datetime.now(UTC),
            )
            .values(payload=None, download_token_hash=None)
        )
        await db.commit()
