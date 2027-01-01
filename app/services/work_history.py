"""What a goal's searches did over a period: every run that ended, what each one
found, and the totals. Read from the runs themselves; nothing is counted twice."""

from __future__ import annotations

from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from statistics import median
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.db import goal_work as work_db
from app.goals import service as goals_service
from app.models.pipeline_run import PipelineRun
from app.schemas.work import (
    WorkDay,
    WorkFound,
    WorkHistoryItem,
    WorkHistoryOut,
    WorkItem,
    WorkKind,
    WorkKindTotal,
    WorkStats,
    WorkStatus,
)
from app.services import goal_work
from app.utils.domain import company_name

# The most runs one read looks at, newest first.
MOST_RUNS = 500
FIRST_FOUND = 5
# A goal has one of these. The rest of its work serves it.
MAIN_SEARCHES = ("job_search", "customer_search", "people_search")


async def read(
    db: AsyncSession,
    *,
    user_id: UUID,
    goal_id: UUID,
    days: int,
    utc_offset: int = 0,
    q: str = "",
    kind: WorkKind | None = None,
    status: WorkStatus | None = None,
    from_day: date | None = None,
    to_day: date | None = None,
    limit: int = 20,
    offset: int = 0,
    now: datetime | None = None,
) -> WorkHistoryOut:
    await goals_service.get_goal(db, user_id=user_id, goal_id=goal_id)
    ahead = timedelta(minutes=utc_offset)
    today = ((now or datetime.now(UTC)) + ahead).date()
    first_day = today - timedelta(days=days - 1)
    since = datetime(first_day.year, first_day.month, first_day.day, tzinfo=UTC) - ahead
    runs = await work_db.list_ended_runs(
        db,
        user_id=user_id,
        goal_id=goal_id,
        kinds=list(goal_work.KINDS),
        since=since,
        limit=MOST_RUNS,
    )
    items = await goal_work.run_items(db, user_id=user_id, runs=runs)
    found = await _found(db, user_id=user_id, runs=runs)
    looked_for = {str(run.id): _looked_for(run) for run in runs}
    words = q.casefold().split()
    matching = [
        item
        for item in items
        if (kind is None or item.kind == kind)
        and (status is None or item.status == status)
        and (from_day is None or _day(item, ahead) >= from_day)
        and (to_day is None or _day(item, ahead) <= to_day)
        and _matches(words, [item.about, looked_for[item.id], *(f.name for f in found[item.id])])
    ]
    return WorkHistoryOut(
        items=[
            WorkHistoryItem(
                **item.model_dump(),
                looked_for=looked_for[item.id],
                first_found=found[item.id][:FIRST_FOUND],
            )
            for item in matching[offset : offset + limit]
        ],
        total=len(matching),
        stats=_stats(items, first_day=first_day, days=days, ahead=ahead),
    )


def _day(item: WorkItem, ahead: timedelta) -> date:
    """The caller's own day it ended on."""
    return ((item.finished_at or item.started_at).astimezone(UTC) + ahead).date()


def _looked_for(run: PipelineRun) -> str | None:
    intent = (run.params or {}).get("intent") or {}
    where = intent.get("where") or []
    return " · ".join(part for part in (intent.get("who"), ", ".join(where)) if part) or None


def _matches(words: list[str], texts: list[str | None]) -> bool:
    everything = " ".join(text for text in texts if text).casefold()
    return all(word in everything for word in words)


async def _found(
    db: AsyncSession, *, user_id: UUID, runs: list[PipelineRun]
) -> dict[str, list[WorkFound]]:
    ids: dict[str, list[UUID]] = defaultdict(list)
    for run in runs:
        if run.status == "completed":
            ids[run.kind].append(run.id)
    found: dict[str, list[WorkFound]] = defaultdict(list)
    people = await work_db.people_found(db, user_id=user_id, run_ids=ids["meet_people_find"])
    for run_id, person_id, name in people:
        found[str(run_id)].append(WorkFound(name=name, person_id=person_id))
    customers = await work_db.customers_found(db, user_id=user_id, run_ids=ids["founder_customers"])
    for run_id, names in customers.items():
        found[str(run_id)] = [WorkFound(name=name) for name in names]
    saved = await work_db.companies_saved(db, run_ids=ids["company_match"])
    domains = await work_db.company_domains(
        db, user_id=user_id, ids=list({c for companies in saved.values() for c in companies})
    )
    for run_id, companies in saved.items():
        # One that was deleted since has no name to show.
        found[str(run_id)] = [
            WorkFound(name=company_name(domains[company_id]), company_id=company_id)
            for company_id in companies
            if company_id in domains
        ]
    return found


def _stats(items: list[WorkItem], *, first_day: date, days: int, ahead: timedelta) -> WorkStats:
    by_day = {day: WorkDay(day=day) for day in (first_day + timedelta(days=n) for n in range(days))}
    kinds: dict[WorkKind, WorkKindTotal] = {}
    took = []
    for item in items:
        total = kinds.setdefault(item.kind, WorkKindTotal(kind=item.kind, runs=0, found=0))
        total.runs += 1
        # Competitors and investors are not customers, so they are not added to them.
        counted = 0 if item.task in ("competitors", "investors") else item.found or 0
        total.found += counted
        if item.kind in MAIN_SEARCHES and item.status == "completed" and item.finished_at:
            took.append((item.finished_at - item.started_at).total_seconds())
        day = by_day.get(_day(item, ahead))
        if day is None:
            continue
        if item.status == "failed":
            day.failed += 1
        else:
            day.completed += 1
        if item.kind in MAIN_SEARCHES:
            day.found += counted
    return WorkStats(
        completed=sum(item.status == "completed" for item in items),
        failed=sum(item.status == "failed" for item in items),
        typical_seconds=round(median(took)) if took else None,
        days=list(by_day.values()),
        kinds=sorted(kinds.values(), key=lambda total: total.runs, reverse=True),
    )
