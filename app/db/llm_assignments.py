"""No RLS backstop on this database, so every query here filters by user_id
explicitly. That filter is the authorization boundary, not a convenience."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.llm_assignment import LLMAssignment


async def list_assignments(db: AsyncSession, *, user_id: UUID) -> list[LLMAssignment]:
    result = await db.execute(select(LLMAssignment).where(LLMAssignment.user_id == user_id))
    return list(result.scalars().all())


async def get_assignment(db: AsyncSession, *, user_id: UUID, purpose: str) -> LLMAssignment | None:
    result = await db.execute(
        select(LLMAssignment).where(
            LLMAssignment.user_id == user_id, LLMAssignment.purpose == purpose
        )
    )
    return result.scalar_one_or_none()


async def upsert_assignment(
    db: AsyncSession, *, user_id: UUID, purpose: str, provider: str, model: str
) -> LLMAssignment:
    """ON CONFLICT targets the unique (user_id, purpose), which is also what
    scopes the update - a caller can only ever touch their own row."""
    statement = (
        insert(LLMAssignment)
        .values(user_id=user_id, purpose=purpose, provider=provider, model=model)
        .on_conflict_do_update(
            index_elements=[LLMAssignment.user_id, LLMAssignment.purpose],
            set_={"provider": provider, "model": model, "updated_at": func.now()},
        )
        .returning(LLMAssignment)
    )
    # Without populate_existing, RETURNING hands back the identity map's
    # pre-update instance and a save appears to no-op.
    result = await db.execute(statement, execution_options={"populate_existing": True})
    await db.commit()
    return result.scalar_one()


async def delete_assignment(db: AsyncSession, *, user_id: UUID, purpose: str) -> bool:
    result = await db.execute(
        delete(LLMAssignment)
        .where(LLMAssignment.user_id == user_id, LLMAssignment.purpose == purpose)
        .returning(LLMAssignment.id)
    )
    deleted = result.scalar_one_or_none() is not None
    await db.commit()
    return deleted
