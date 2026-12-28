"""Reads for the page that lists a goal's running and finished work. Every query
filters by user_id: that filter is the authorization boundary."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.company import Company
from app.models.person import Person
from app.models.pipeline_run import PipelineRun
from app.models.pipeline_step import PipelineStep
from app.pipelines.founder_customers.models.founder_result import FounderResult

_ACTIVE = ("pending", "running")


async def list_goal_runs(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, kinds: list[str], finished: int
) -> list[PipelineRun]:
    """Every active run of these kinds, and the last `finished` that ended."""
    mine = select(PipelineRun).where(
        PipelineRun.user_id == user_id,
        PipelineRun.goal_id == goal_id,
        PipelineRun.kind.in_(kinds),
    )
    active = await db.scalars(mine.where(PipelineRun.status.in_(_ACTIVE)))
    ended = await db.scalars(
        mine.where(PipelineRun.status.not_in(_ACTIVE))
        .order_by(func.coalesce(PipelineRun.finished_at, PipelineRun.created_at).desc())
        .limit(finished)
    )
    return [*active, *ended]


async def company_domains(db: AsyncSession, *, user_id: UUID, ids: list[UUID]) -> dict[UUID, str]:
    if not ids:
        return {}
    rows = await db.execute(
        select(Company.id, Company.domain).where(Company.user_id == user_id, Company.id.in_(ids))
    )
    return {company_id: domain for company_id, domain in rows.all()}


async def person_names(db: AsyncSession, *, user_id: UUID, ids: list[UUID]) -> dict[UUID, str]:
    if not ids:
        return {}
    rows = await db.execute(
        select(Person.id, Person.name).where(Person.user_id == user_id, Person.id.in_(ids))
    )
    return {person_id: name for person_id, name in rows.all() if name}


async def found_counts(
    db: AsyncSession, *, user_id: UUID, runs: list[PipelineRun]
) -> dict[UUID, int]:
    """What each finished run found: jobs kept, contacts, customers or people."""
    done: dict[str, list[UUID]] = {}
    for run in runs:
        if run.status == "completed":
            done.setdefault(run.kind, []).append(run.id)
    counts: dict[UUID, int] = {}
    stepped = done.get("company_match", []) + done.get("job_people_find", [])
    if stepped:
        rows = await db.execute(
            select(PipelineStep.pipeline_run_id, PipelineStep.output)
            .where(PipelineStep.pipeline_run_id.in_(stepped), PipelineStep.status == "succeeded")
            .order_by(PipelineStep.started_at)
        )
        for run_id, output in rows.all():
            saved = (output or {}).get("saved_company_ids")
            if saved is not None:
                counts[run_id] = len(saved)
            elif "ways" in (output or {}):
                counts[run_id] = output.get("found", 0)
    if customers := done.get("founder_customers"):
        rows = await db.execute(
            select(
                FounderResult.pipeline_run_id,
                func.jsonb_array_length(FounderResult.result["customers"]),
            ).where(FounderResult.user_id == user_id, FounderResult.pipeline_run_id.in_(customers))
        )
        counts.update({run_id: found or 0 for run_id, found in rows.all()})
    if people := done.get("meet_people_find"):
        rows = await db.execute(
            select(Person.run_id, func.count())
            .where(Person.user_id == user_id, Person.run_id.in_(people))
            .group_by(Person.run_id)
        )
        counts.update(dict.fromkeys(people, 0))
        counts.update({run_id: found for run_id, found in rows.all()})
    return counts
