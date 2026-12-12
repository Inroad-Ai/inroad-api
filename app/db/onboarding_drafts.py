"""One draft per user. Every query filters by user_id, like the rest of db/."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import delete, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.onboarding_draft import OnboardingDraft


async def get_draft(db: AsyncSession, *, user_id: UUID) -> OnboardingDraft | None:
    # The upsert and updates below bypass the identity map, so reload each time.
    result = await db.execute(
        select(OnboardingDraft)
        .where(OnboardingDraft.user_id == user_id)
        .execution_options(populate_existing=True)
    )
    return result.scalar_one_or_none()


async def start_draft(
    db: AsyncSession, *, user_id: UUID, found: list[dict[str, Any]], ttl: timedelta
) -> OnboardingDraft:
    """Creates the draft, or resets the lookup half of an existing one. What
    the person already typed (`draft`, `about`, `goal`) stays."""
    expires_at = datetime.now(UTC) + ttl
    statement = (
        insert(OnboardingDraft)
        .values(user_id=user_id, found=found, lookup_status="pending", expires_at=expires_at)
        .on_conflict_do_update(
            index_elements=[OnboardingDraft.user_id],
            set_={
                "found": found,
                "lookup_status": "pending",
                "run_id": None,
                "expires_at": expires_at,
            },
        )
        .returning(OnboardingDraft)
    )
    result = await db.execute(statement)
    await db.commit()
    return result.scalar_one()


async def set_run(db: AsyncSession, *, user_id: UUID, run_id: UUID) -> None:
    await db.execute(
        update(OnboardingDraft).where(OnboardingDraft.user_id == user_id).values(run_id=run_id)
    )
    await db.commit()


async def set_found(
    db: AsyncSession, *, user_id: UUID, found: list[dict[str, Any]], status: str
) -> None:
    await db.execute(
        update(OnboardingDraft)
        .where(OnboardingDraft.user_id == user_id)
        .values(found=found, lookup_status=status)
    )
    await db.commit()


async def set_status(db: AsyncSession, *, user_id: UUID, status: str) -> None:
    await db.execute(
        update(OnboardingDraft)
        .where(OnboardingDraft.user_id == user_id)
        .values(lookup_status=status)
    )
    await db.commit()


async def save_edits(db: AsyncSession, *, user_id: UUID, values: dict[str, Any]) -> None:
    await db.execute(
        update(OnboardingDraft).where(OnboardingDraft.user_id == user_id).values(**values)
    )
    await db.commit()


async def delete_draft(db: AsyncSession, *, user_id: UUID) -> None:
    await db.execute(delete(OnboardingDraft).where(OnboardingDraft.user_id == user_id))
    await db.commit()


async def purge_expired(db: AsyncSession, *, now: datetime) -> int:
    """Housekeeping across users, so it takes no user_id: it only deletes."""
    result = await db.execute(delete(OnboardingDraft).where(OnboardingDraft.expires_at <= now))
    await db.commit()
    return result.rowcount or 0
