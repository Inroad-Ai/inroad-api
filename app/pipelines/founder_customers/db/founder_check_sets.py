from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.pipelines.founder_customers.models.founder_check_set import FounderCheckSet


async def get_checks(
    db: AsyncSession, *, user_id: UUID, product_id: UUID
) -> list[dict[str, Any]] | None:
    """None: the founder has saved none. An empty list is a saved choice."""
    return await db.scalar(
        select(FounderCheckSet.checks).where(
            FounderCheckSet.product_id == product_id, FounderCheckSet.user_id == user_id
        )
    )


async def save_checks(
    db: AsyncSession, *, user_id: UUID, product_id: UUID, checks: list[dict[str, Any]]
) -> None:
    statement = insert(FounderCheckSet).values(
        product_id=product_id, user_id=user_id, checks=checks
    )
    await db.execute(
        statement.on_conflict_do_update(
            index_elements=[FounderCheckSet.product_id],
            set_={"checks": statement.excluded.checks, "updated_at": func.now()},
            where=FounderCheckSet.user_id == user_id,
        )
    )
    await db.commit()
