"""No RLS backstop on this database, so every query here filters by user_id, except the
sweep for failed runs, the lookup by Polar order, which carry no user yet, and who has a plan."""

from __future__ import annotations

from collections.abc import Collection
from datetime import datetime
from uuid import UUID

from sqlalchemy import String, cast, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.billing import CreditCharge, CreditLot, Subscription
from app.models.pipeline_run import PipelineRun


async def lock_user(db: AsyncSession, *, user_id: UUID) -> None:
    """One credit decision at a time per person, until the transaction ends."""
    await db.execute(
        select(func.pg_advisory_xact_lock(func.hashtextextended(f"credits:{user_id}", 0)))
    )


async def open_charge(db: AsyncSession, *, user_id: UUID, ref: str) -> CreditCharge | None:
    return await db.scalar(
        select(CreditCharge)
        .where(
            CreditCharge.user_id == user_id,
            CreditCharge.ref == ref,
            CreditCharge.returned_at.is_(None),
        )
        .execution_options(populate_existing=True)
    )


async def free_used(db: AsyncSession, *, user_id: UUID, since: datetime) -> dict[str, int]:
    rows = await db.execute(
        select(CreditCharge.action, func.count())
        .where(
            CreditCharge.user_id == user_id,
            CreditCharge.free.is_(True),
            CreditCharge.returned_at.is_(None),
            CreditCharge.created_at >= since,
        )
        .group_by(CreditCharge.action)
    )
    return {action: count for action, count in rows.all()}


async def live_lots(db: AsyncSession, *, user_id: UUID, now: datetime) -> list[CreditLot]:
    """Soonest to expire first, which is the order they are spent in."""
    rows = await db.scalars(
        select(CreditLot)
        .where(CreditLot.user_id == user_id, CreditLot.expires_at > now, CreditLot.remaining != 0)
        .order_by(CreditLot.expires_at, CreditLot.id)
        .execution_options(populate_existing=True)
    )
    return list(rows)


async def people_with_a_plan(
    db: AsyncSession, *, now: datetime, statuses: Collection[str]
) -> set[UUID]:
    """Everyone with a live subscription or credits left: for the system jobs only."""
    subscribed = await db.scalars(
        select(Subscription.user_id).where(Subscription.status.in_(statuses))
    )
    with_credits = await db.scalars(
        select(CreditLot.user_id)
        .where(CreditLot.expires_at > now)
        .group_by(CreditLot.user_id)
        .having(func.sum(CreditLot.remaining) > 0)
    )
    return {*subscribed, *with_credits}


async def lots_by_id(db: AsyncSession, *, user_id: UUID, ids: list[UUID]) -> list[CreditLot]:
    rows = await db.scalars(
        select(CreditLot)
        .where(CreditLot.user_id == user_id, CreditLot.id.in_(ids))
        .execution_options(populate_existing=True)
    )
    return list(rows)


async def recent_charges(db: AsyncSession, *, user_id: UUID, limit: int) -> list[CreditCharge]:
    rows = await db.scalars(
        select(CreditCharge)
        .where(CreditCharge.user_id == user_id)
        .order_by(CreditCharge.created_at.desc())
        .limit(limit)
    )
    return list(rows)


async def charges_of_failed_runs(
    db: AsyncSession, *, since: datetime, limit: int, user_id: UUID | None = None
) -> list[tuple[UUID, str]]:
    """Who to give credits back to, and for which run. Across all users without a user_id:
    a sweep that only ever returns credits."""
    statement = (
        select(CreditCharge.user_id, CreditCharge.ref)
        .join(
            PipelineRun,
            (cast(PipelineRun.id, String) == CreditCharge.ref)
            & (PipelineRun.user_id == CreditCharge.user_id),
        )
        .where(
            CreditCharge.returned_at.is_(None),
            CreditCharge.created_at >= since,
            PipelineRun.status == "failed",
        )
        .limit(limit)
    )
    if user_id is not None:
        statement = statement.where(CreditCharge.user_id == user_id)
    return [(owner, ref) for owner, ref in (await db.execute(statement)).all()]


async def add_lot(
    db: AsyncSession,
    *,
    user_id: UUID,
    source: str,
    order_id: str,
    credits: int,
    expires_at: datetime,
) -> None:
    await db.execute(
        insert(CreditLot)
        .values(
            user_id=user_id,
            source=source,
            order_id=order_id,
            granted=credits,
            remaining=credits,
            expires_at=expires_at,
        )
        .on_conflict_do_nothing(index_elements=[CreditLot.order_id])
    )


async def lot_for_order(db: AsyncSession, *, user_id: UUID, order_id: str) -> CreditLot | None:
    return await db.scalar(
        select(CreditLot)
        .where(CreditLot.user_id == user_id, CreditLot.order_id == order_id)
        .execution_options(populate_existing=True)
    )


async def get_subscription(db: AsyncSession, *, user_id: UUID) -> Subscription | None:
    return await db.scalar(
        select(Subscription)
        .where(Subscription.user_id == user_id)
        .execution_options(populate_existing=True)
    )
