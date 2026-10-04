"""User-scoped, bounded queries for the Overview action list."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.models.company import Company
from app.models.outreach_draft import OutreachDraft
from app.models.person import Person
from app.models.pipeline_run import PipelineRun
from app.models.pipeline_step import PipelineStep

ACTION_LIMIT = 5


async def sent_outreach_count(db: AsyncSession, *, user_id: UUID) -> int:
    return (
        await db.scalar(
            select(func.count())
            .select_from(OutreachDraft)
            .where(OutreachDraft.user_id == user_id, OutreachDraft.sent_at.is_not(None))
        )
        or 0
    )


async def company_actions(
    db: AsyncSession, *, user_id: UUID, filters: list[ColumnElement[bool]], newest: bool = False
) -> tuple[list[Company], int]:
    conditions = [Company.user_id == user_id, *filters]
    total = await db.scalar(select(func.count()).select_from(Company).where(*conditions)) or 0
    order = Company.updated_at.desc() if newest else Company.updated_at.asc()
    rows = await db.scalars(
        select(Company).where(*conditions).order_by(order, Company.id).limit(ACTION_LIMIT)
    )
    return list(rows.all()), total


async def people_actions(
    db: AsyncSession, *, user_id: UUID, filters: list[ColumnElement[bool]], newest: bool = False
) -> tuple[list[tuple[Person, Company]], int]:
    conditions = [Person.user_id == user_id, Company.user_id == user_id, *filters]
    total = (
        await db.scalar(
            select(func.count())
            .select_from(Person)
            .join(Company, Company.id == Person.company_id)
            .where(*conditions)
        )
        or 0
    )
    order = Person.updated_at.desc() if newest else Person.contacted_at.asc()
    rows = await db.execute(
        select(Person, Company)
        .join(Company, Company.id == Person.company_id)
        .where(*conditions)
        .order_by(order, Person.id)
        .limit(ACTION_LIMIT)
    )
    return [(person, company) for person, company in rows.all()], total


async def latest_match_company_ids(db: AsyncSession, *, user_id: UUID) -> list[UUID]:
    result = await db.scalar(
        select(PipelineStep.output)
        .join(PipelineRun, PipelineRun.id == PipelineStep.pipeline_run_id)
        .where(
            PipelineRun.user_id == user_id,
            PipelineRun.kind == "company_match",
            PipelineRun.status == "completed",
            PipelineStep.step_name == "save_matches",
            PipelineStep.status == "succeeded",
        )
        .order_by(PipelineRun.finished_at.desc())
        .limit(1)
    )
    return [UUID(value) for value in (result or {}).get("saved_company_ids", [])]
