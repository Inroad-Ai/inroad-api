"""Cross-user pipeline and research run reads for the admin API."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import case, func, literal, or_, select, union_all
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.company import Company
from app.models.pipeline_run import PipelineRun
from app.models.pipeline_step import PipelineStep
from app.models.research_run import ResearchRun
from app.models.user import User


async def get_user_id_by_email(db: AsyncSession, *, email: str) -> UUID | None:
    """Resolve an admin-supplied email without leaking it into run/audit records."""
    return await db.scalar(select(User.id).where(func.lower(User.email) == email.strip().lower()))


def _combined_runs():
    pipeline = select(
        literal("pipeline").label("source"),
        PipelineRun.id.label("id"),
        PipelineRun.user_id.label("user_id"),
        PipelineRun.kind.label("kind"),
        PipelineRun.status.label("status"),
        PipelineRun.created_at.label("created_at"),
        PipelineRun.started_at.label("started_at"),
        PipelineRun.finished_at.label("finished_at"),
        PipelineRun.error_code.label("error_code"),
        PipelineRun.error.label("error"),
        literal(False).label("partial"),
        literal(None).label("company_id"),
        literal(None).label("company_domain"),
    )
    research = select(
        literal("research").label("source"),
        ResearchRun.id.label("id"),
        ResearchRun.user_id.label("user_id"),
        literal("research").label("kind"),
        case((ResearchRun.partial.is_(True), literal("partial")), else_=literal("completed")).label(
            "status"
        ),
        ResearchRun.created_at.label("created_at"),
        literal(None).label("started_at"),
        literal(None).label("finished_at"),
        literal(None).label("error_code"),
        literal(None).label("error"),
        ResearchRun.partial.label("partial"),
        ResearchRun.company_id.label("company_id"),
        Company.domain.label("company_domain"),
    )
    research = research.join(Company, Company.id == ResearchRun.company_id)
    return union_all(pipeline, research).subquery("admin_runs")


async def list_page(
    db: AsyncSession,
    *,
    kind: str | None,
    status: str | None,
    user_id: UUID | None,
    created_from: datetime | None,
    created_to: datetime | None,
    before: tuple[datetime, UUID] | None,
    limit: int,
    failures_only: bool = False,
):
    rows = _combined_runs()
    statement = select(rows)
    if kind:
        statement = statement.where(rows.c.kind == kind)
    if status:
        statement = statement.where(rows.c.status == status)
    if user_id:
        statement = statement.where(rows.c.user_id == user_id)
    if created_from:
        statement = statement.where(rows.c.created_at >= created_from)
    if created_to:
        statement = statement.where(rows.c.created_at <= created_to)
    if failures_only:
        statement = statement.where(or_(rows.c.status == "failed", rows.c.partial.is_(True)))
    if before:
        statement = statement.where(
            or_(
                rows.c.created_at < before[0],
                (rows.c.created_at == before[0]) & (rows.c.id < before[1]),
            )
        )
    statement = statement.order_by(rows.c.created_at.desc(), rows.c.id.desc()).limit(limit + 1)
    return list((await db.execute(statement)).mappings().all())


async def get_pipeline_run(db: AsyncSession, *, run_id: UUID) -> PipelineRun | None:
    return await db.scalar(select(PipelineRun).where(PipelineRun.id == run_id))


async def get_research_run(db: AsyncSession, *, run_id: UUID) -> ResearchRun | None:
    return await db.scalar(select(ResearchRun).where(ResearchRun.id == run_id))


async def list_steps(db: AsyncSession, *, pipeline_run_id: UUID) -> list[PipelineStep]:
    return list(
        (
            await db.scalars(
                select(PipelineStep)
                .where(PipelineStep.pipeline_run_id == pipeline_run_id)
                .order_by(PipelineStep.started_at)
            )
        ).all()
    )


async def add_retry(db: AsyncSession, *, original: PipelineRun) -> PipelineRun:
    """Leaves the commit to the caller so the run and its audit record land together."""
    retry = PipelineRun(
        user_id=original.user_id,
        kind=original.kind,
        params=original.params,
        status="pending",
    )
    db.add(retry)
    await db.flush()
    return retry
