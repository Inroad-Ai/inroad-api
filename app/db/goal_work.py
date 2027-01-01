"""Reads for the page that lists a goal's running and finished work. Every query
filters by user_id: that filter is the authorization boundary."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import ColumnElement, case, cast, func, select
from sqlalchemy.dialects.postgresql import JSONPATH
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import companies as companies_db
from app.models.company import Company
from app.models.person import Person
from app.models.pipeline_run import PipelineRun
from app.models.pipeline_step import PipelineStep
from app.pipelines.founder_customers.models.founder_result import FounderResult
from app.pipelines.meet_people.models.meet_people import MeetPeopleResult

_ACTIVE = ("pending", "running")
# A customer nobody read yet may still fit, so it is not found. Older rows do not say.
_DECIDED = "$.customers[*] ? (!(@.checked == false))"


def _listed() -> ColumnElement[Any]:
    """What a customer search was for: its competitors, its investors, or its customers.
    The query joins `PipelineRun`."""
    task = PipelineRun.params["ask"]["task"].astext

    def items(path: str) -> ColumnElement[Any]:
        return func.jsonb_path_query_array(FounderResult.result, cast(path, JSONPATH))

    return case(
        (task == "competitors", items("$.competitors[*]")),
        (task == "investors", items("$.investors[*]")),
        else_=items(_DECIDED),
    )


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


async def list_ended_runs(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, kinds: list[str], since: datetime, limit: int
) -> list[PipelineRun]:
    """The runs that ended since then, newest first."""
    ended_at = func.coalesce(PipelineRun.finished_at, PipelineRun.created_at)
    rows = await db.scalars(
        select(PipelineRun)
        .where(
            PipelineRun.user_id == user_id,
            PipelineRun.goal_id == goal_id,
            PipelineRun.kind.in_(kinds),
            PipelineRun.status.not_in(_ACTIVE),
            ended_at >= since,
        )
        .order_by(ended_at.desc(), PipelineRun.id)
        .limit(limit)
    )
    return list(rows)


async def people_found(
    db: AsyncSession, *, user_id: UUID, run_ids: list[UUID]
) -> list[tuple[UUID, UUID, str]]:
    """(run, person, name) for everyone these runs found, best first."""
    if not run_ids:
        return []
    rows = await db.execute(
        select(Person.run_id, Person.id, Person.name)
        .where(Person.user_id == user_id, Person.run_id.in_(run_ids), Person.name.is_not(None))
        .order_by(Person.rank_score.desc().nulls_last(), Person.name)
    )
    return [(run_id, person_id, name) for run_id, person_id, name in rows.all()]


async def customers_found(
    db: AsyncSession, *, user_id: UUID, run_ids: list[UUID]
) -> dict[UUID, list[str]]:
    """The names of what each customer search found, in its own order."""
    if not run_ids:
        return {}
    rows = await db.execute(
        select(
            FounderResult.pipeline_run_id,
            func.jsonb_path_query_array(_listed(), cast("$[*].name", JSONPATH)),
        )
        .join(PipelineRun, PipelineRun.id == FounderResult.pipeline_run_id)
        .where(FounderResult.user_id == user_id, FounderResult.pipeline_run_id.in_(run_ids))
    )
    return {run_id: [n for n in names or [] if isinstance(n, str)] for run_id, names in rows.all()}


async def companies_saved(db: AsyncSession, *, run_ids: list[UUID]) -> dict[UUID, list[UUID]]:
    """The companies each job search saved. The caller's own runs only."""
    if not run_ids:
        return {}
    saved = PipelineStep.output["saved_company_ids"]
    rows = await db.execute(
        select(PipelineStep.pipeline_run_id, saved)
        .where(
            PipelineStep.pipeline_run_id.in_(run_ids),
            PipelineStep.status == "succeeded",
            func.jsonb_typeof(saved) == "array",
        )
        .order_by(PipelineStep.started_at)
    )
    return {run_id: _uuids(ids) for run_id, ids in rows.all()}


def _uuids(values: list[str]) -> list[UUID]:
    ids = []
    for value in values:
        try:
            ids.append(UUID(str(value)))
        except ValueError:
            continue
    return ids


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
        kept: dict[UUID, list[str]] = {}
        for run_id, output in rows.all():
            saved = (output or {}).get("saved_company_ids")
            if saved is not None:
                kept[run_id] = saved
            elif "ways" in (output or {}):
                counts[run_id] = output.get("found", 0)
        leads = await companies_db.without_opening(
            db, user_id=user_id, company_ids=_uuids([i for ids in kept.values() for i in ids])
        )
        for run_id, ids in kept.items():
            counts[run_id] = len(ids) - len(leads.intersection(_uuids(ids)))
    if customers := done.get("founder_customers"):
        rows = await db.execute(
            select(FounderResult.pipeline_run_id, func.jsonb_array_length(_listed()))
            .join(PipelineRun, PipelineRun.id == FounderResult.pipeline_run_id)
            .where(FounderResult.user_id == user_id, FounderResult.pipeline_run_id.in_(customers))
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
        # A later search that finds someone again takes them over, so the number a run
        # wrote down when it ended is the one that stays right.
        kept = MeetPeopleResult.counts["kept"]
        rows = await db.execute(
            select(MeetPeopleResult.run_id, kept).where(
                MeetPeopleResult.user_id == user_id,
                MeetPeopleResult.run_id.in_(people),
                func.jsonb_typeof(kept) == "number",
            )
        )
        counts.update({run_id: found for run_id, found in rows.all()})
    return counts
