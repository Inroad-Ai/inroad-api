"""No RLS backstop on this database, so every query here filters by user_id
explicitly. That filter is the authorization boundary, not a convenience."""

from __future__ import annotations

from datetime import date
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enrichment_usage import EnrichmentUsage


async def lookups_used(db: AsyncSession, *, user_id: UUID, month: date) -> int:
    used = await db.scalar(
        select(EnrichmentUsage.lookups).where(
            EnrichmentUsage.user_id == user_id, EnrichmentUsage.month == month
        )
    )
    return used or 0


async def try_spend_lookup(db: AsyncSession, *, user_id: UUID, month: date, cap: int) -> bool:
    """Counts one lookup unless the month's cap is already reached. One
    atomic upsert, so concurrent requests cannot both take the last one.
    Commits: a spent lookup stays spent even if the caller rolls back."""
    if cap <= 0:
        return False
    statement = insert(EnrichmentUsage).values(user_id=user_id, month=month, lookups=1)
    statement = statement.on_conflict_do_update(
        index_elements=[EnrichmentUsage.user_id, EnrichmentUsage.month],
        set_={"lookups": EnrichmentUsage.lookups + 1},
        where=EnrichmentUsage.lookups < cap,
    ).returning(EnrichmentUsage.lookups)
    spent = (await db.execute(statement)).scalar_one_or_none()
    await db.commit()
    return spent is not None
