"""No RLS backstop on this database, so every query here filters by user_id
and goal_id explicitly. That filter is the authorization boundary."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.pipelines.founder_customers.models.founder_product import FounderProduct


async def list_products(db: AsyncSession, *, user_id: UUID, goal_id: UUID) -> list[FounderProduct]:
    result = await db.execute(
        select(FounderProduct)
        .where(FounderProduct.user_id == user_id, FounderProduct.goal_id == goal_id)
        .order_by(FounderProduct.created_at.asc(), FounderProduct.id.asc())
    )
    return list(result.scalars().all())


async def count_products(db: AsyncSession, *, user_id: UUID, goal_id: UUID) -> int:
    return int(
        await db.scalar(
            select(func.count())
            .select_from(FounderProduct)
            .where(FounderProduct.user_id == user_id, FounderProduct.goal_id == goal_id)
        )
        or 0
    )


async def get_product(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, product_id: UUID
) -> FounderProduct | None:
    result = await db.execute(
        select(FounderProduct).where(
            FounderProduct.id == product_id,
            FounderProduct.user_id == user_id,
            FounderProduct.goal_id == goal_id,
        )
    )
    return result.scalar_one_or_none()


async def create_product(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, intent: dict[str, Any]
) -> FounderProduct:
    # now() is fixed for the whole transaction; products made in one keep their order.
    product = FounderProduct(
        user_id=user_id, goal_id=goal_id, intent=intent, created_at=datetime.now(UTC)
    )
    db.add(product)
    await db.commit()
    await db.refresh(product)
    return product


async def update_product(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, product_id: UUID, values: dict[str, Any]
) -> FounderProduct | None:
    result = await db.execute(
        update(FounderProduct)
        .where(
            FounderProduct.id == product_id,
            FounderProduct.user_id == user_id,
            FounderProduct.goal_id == goal_id,
        )
        .values(**values, updated_at=func.now())
        .returning(FounderProduct)
    )
    product = result.scalar_one_or_none()
    await db.commit()
    return product


async def mark_brief_requested(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, product_id: UUID
) -> bool:
    result = await db.execute(
        update(FounderProduct)
        .where(
            FounderProduct.id == product_id,
            FounderProduct.user_id == user_id,
            FounderProduct.goal_id == goal_id,
        )
        .values(brief_requested_at=datetime.now(UTC))
    )
    await db.commit()
    return bool(result.rowcount)


async def delete_product(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, product_id: UUID
) -> bool:
    result = await db.execute(
        delete(FounderProduct).where(
            FounderProduct.id == product_id,
            FounderProduct.user_id == user_id,
            FounderProduct.goal_id == goal_id,
        )
    )
    await db.commit()
    return bool(result.rowcount)
