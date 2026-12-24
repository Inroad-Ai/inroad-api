from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.pipelines.founder_customers.models.founder_result import FounderResult


async def save_founder_result(
    db: AsyncSession, *, user_id: UUID, pipeline_run_id: UUID, result: dict[str, Any]
) -> None:
    """Replaces an earlier answer for the same run, so a retried job writes
    once."""
    statement = insert(FounderResult).values(
        user_id=user_id, pipeline_run_id=pipeline_run_id, result=result
    )
    await db.execute(
        statement.on_conflict_do_update(
            index_elements=[FounderResult.pipeline_run_id],
            set_={"result": statement.excluded.result},
            where=FounderResult.user_id == user_id,
        )
    )
    await db.commit()


async def get_founder_results(
    db: AsyncSession, *, user_id: UUID, pipeline_run_ids: list[UUID]
) -> dict[UUID, dict[str, Any]]:
    if not pipeline_run_ids:
        return {}
    rows = await db.execute(
        select(FounderResult.pipeline_run_id, FounderResult.result).where(
            FounderResult.pipeline_run_id.in_(pipeline_run_ids), FounderResult.user_id == user_id
        )
    )
    return {run_id: result for run_id, result in rows.all()}


async def get_founder_result(
    db: AsyncSession, *, user_id: UUID, pipeline_run_id: UUID
) -> dict[str, Any] | None:
    return await db.scalar(
        select(FounderResult.result).where(
            FounderResult.pipeline_run_id == pipeline_run_id, FounderResult.user_id == user_id
        )
    )
