"""No RLS backstop on this database, so every query a founder causes filters by
user_id. The exceptions say so: the cron's sweep and the job's own run check."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.pipeline_run import PipelineRun
from app.pipelines.founder_customers.models.founder_search_setting import (
    FounderAlert,
    FounderSearchSetting,
)

STOPPED = "stopped"
_DUE_BATCH = 100


async def get_setting(
    db: AsyncSession, *, user_id: UUID, product_id: UUID
) -> FounderSearchSetting | None:
    return await db.scalar(
        select(FounderSearchSetting)
        .where(
            FounderSearchSetting.product_id == product_id,
            FounderSearchSetting.user_id == user_id,
        )
        .execution_options(populate_existing=True)
    )


async def save_setting(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, product_id: UUID, values: dict[str, Any]
) -> None:
    statement = insert(FounderSearchSetting).values(
        product_id=product_id, user_id=user_id, goal_id=goal_id, **values
    )
    await db.execute(
        statement.on_conflict_do_update(
            index_elements=[FounderSearchSetting.product_id],
            set_={**values, "updated_at": datetime.now(UTC)},
            where=FounderSearchSetting.user_id == user_id,
        )
    )
    await db.commit()


async def list_due(db: AsyncSession, *, now: datetime) -> list[FounderSearchSetting]:
    """Across all users: the cron only starts searches a founder asked for."""
    result = await db.execute(
        select(FounderSearchSetting)
        .where(FounderSearchSetting.next_run_at <= now)
        .order_by(FounderSearchSetting.next_run_at)
        .limit(_DUE_BATCH)
        .execution_options(populate_existing=True)
    )
    return list(result.scalars().all())


async def mark_stopped(db: AsyncSession, *, user_id: UUID, run_id: UUID) -> bool:
    """Ends a pending or running run as stopped by the founder. False when it
    had already ended."""
    result = await db.execute(
        update(PipelineRun)
        .where(
            PipelineRun.id == run_id,
            PipelineRun.user_id == user_id,
            PipelineRun.status.in_(("pending", "running")),
        )
        .values(status="completed", error_code=STOPPED, finished_at=datetime.now(UTC))
        .execution_options(synchronize_session=False)
    )
    await db.commit()
    return bool(result.rowcount)


async def is_stopped(db: AsyncSession, *, run_id: UUID) -> bool:
    code = await db.scalar(select(PipelineRun.error_code).where(PipelineRun.id == run_id))
    return code == STOPPED


async def add_alert(
    db: AsyncSession,
    *,
    user_id: UUID,
    goal_id: UUID,
    product_id: UUID,
    run_id: UUID,
    found: int,
    names: list[str],
) -> None:
    """One notice per run: a retried save adds nothing."""
    await db.execute(
        insert(FounderAlert)
        .values(
            user_id=user_id,
            goal_id=goal_id,
            product_id=product_id,
            run_id=run_id,
            found=found,
            names=names,
        )
        .on_conflict_do_nothing(index_elements=[FounderAlert.run_id])
    )
    await db.commit()


async def list_alerts(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, limit: int
) -> list[FounderAlert]:
    result = await db.execute(
        select(FounderAlert)
        .where(FounderAlert.user_id == user_id, FounderAlert.goal_id == goal_id)
        .order_by(FounderAlert.created_at.desc())
        .limit(limit)
    )
    return list(result.scalars().all())
