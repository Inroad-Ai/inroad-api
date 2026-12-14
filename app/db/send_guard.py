"""No RLS backstop on this database, so every query here filters by user_id
explicitly. That filter is the authorization boundary, not a convenience."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import delete, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.contact_ledger import ContactLedger
from app.models.do_not_contact import DoNotContact


async def lock_user_sends(db: AsyncSession, *, user_id: UUID) -> None:
    """Serialises send decisions for one user until the transaction ends, so
    two goals cannot both pass the window or the cap for the same moment."""
    await db.execute(
        select(func.pg_advisory_xact_lock(func.hashtextextended(f"sends:{user_id}", 0)))
    )


async def is_blocked(db: AsyncSession, *, user_id: UUID, email: str, domain: str) -> bool:
    row = await db.scalar(
        select(DoNotContact.id)
        .where(
            DoNotContact.user_id == user_id,
            or_(
                (DoNotContact.kind == "email") & (DoNotContact.value == email),
                (DoNotContact.kind == "domain") & (DoNotContact.value == domain),
            ),
        )
        .limit(1)
    )
    return row is not None


async def last_send_from_other_goal(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, email: str, since: datetime
) -> datetime | None:
    """A cleared goal link (the goal was deleted) counts as another goal."""
    return await db.scalar(
        select(func.max(ContactLedger.sent_at)).where(
            ContactLedger.user_id == user_id,
            ContactLedger.email == email,
            ContactLedger.sent_at >= since,
            or_(ContactLedger.goal_id.is_(None), ContactLedger.goal_id != goal_id),
        )
    )


async def count_sends_since(db: AsyncSession, *, user_id: UUID, since: datetime) -> int:
    count = await db.scalar(
        select(func.count())
        .select_from(ContactLedger)
        .where(ContactLedger.user_id == user_id, ContactLedger.sent_at >= since)
    )
    return count or 0


async def record_send(db: AsyncSession, *, user_id: UUID, goal_id: UUID, email: str) -> UUID:
    row = ContactLedger(user_id=user_id, goal_id=goal_id, email=email)
    db.add(row)
    await db.flush()
    return row.id


async def release_send(db: AsyncSession, *, user_id: UUID, ledger_id: UUID) -> None:
    await db.execute(
        delete(ContactLedger).where(ContactLedger.id == ledger_id, ContactLedger.user_id == user_id)
    )


async def list_blocked(db: AsyncSession, *, user_id: UUID) -> list[DoNotContact]:
    result = await db.execute(
        select(DoNotContact)
        .where(DoNotContact.user_id == user_id)
        .order_by(DoNotContact.created_at.desc(), DoNotContact.id)
    )
    return list(result.scalars().all())


async def add_blocked(
    db: AsyncSession, *, user_id: UUID, kind: str, value: str, reason: str | None
) -> DoNotContact:
    statement = (
        insert(DoNotContact)
        .values(user_id=user_id, kind=kind, value=value, reason=reason)
        .on_conflict_do_update(
            constraint="do_not_contact_user_kind_value_key", set_={"reason": reason}
        )
        .returning(DoNotContact)
    )
    result = await db.execute(statement, execution_options={"populate_existing": True})
    row = result.scalar_one()
    await db.commit()
    return row


async def remove_blocked(db: AsyncSession, *, user_id: UUID, entry_id: UUID) -> bool:
    result = await db.execute(
        delete(DoNotContact).where(DoNotContact.id == entry_id, DoNotContact.user_id == user_id)
    )
    await db.commit()
    return result.rowcount > 0
