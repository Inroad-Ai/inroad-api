"""A meet people run: started once per goal at a time, read back with the
people it found and how it went. Find more starts past the rounds the last
search used, with its plan."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core import arq_pool
from app.core.errors import AppError
from app.db import pipeline_run as pipeline_run_db
from app.db import pipeline_step as pipeline_step_db
from app.goals import runs as goal_runs
from app.goals import service as goals_service
from app.journeys.meet_people.schemas import MeetPeopleIntent
from app.models.person import Person
from app.models.pipeline_run import PipelineRun
from app.outreach_evidence import db as evidence_db
from app.pipelines.meet_people.core.errors import MeetRunNotFound
from app.pipelines.meet_people.db import meet_people as meet_db
from app.pipelines.meet_people.schemas.meet import (
    MeetCounts,
    MeetGoalPeople,
    MeetPeopleRun,
    MeetPerson,
    MeetPreviewPerson,
    MeetRunIntent,
    MeetSearchGroup,
    RefineOption,
)
from app.pipelines.meet_people.schemas.sourcing import SourcingPlan
from app.pipelines.meet_people.services import describe, people_search, preview, progress, views

KIND = "meet_people_find"
# Fewer than this after the widest round: the user is asked to widen.
FEW = 3
MAX_GOAL_RUNS = 50
SEARCH_RUNNING = AppError(
    "search_already_running",
    "A search is already running for this goal. Stop it or let it finish first.",
    status_code=409,
)
AS_WIDE_AS_IT_GETS = AppError(
    "search_as_wide_as_it_gets",
    "We searched as wide as we can. Change who or where to look elsewhere.",
    status_code=409,
)


@dataclass(frozen=True)
class RunStart:
    """What the job needs: the run's words, its first round and, for Find
    more, the last search's plan (so planning is skipped)."""

    intent: MeetPeopleIntent
    start_round: int = 0
    plan: SourcingPlan | None = None
    find_more: bool = False


async def _find_more_params(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, intent: MeetPeopleIntent
) -> dict[str, Any] | None:
    """The round after the last search's last round, with its plan. None when
    there is no finished search with these words to go on from: a fresh search
    then. Raises when no wider round is left."""
    last = await _latest(db, user_id=user_id, goal_id=goal_id)
    if last is None or last.status != "completed":
        return None
    if (last.params or {}).get("intent") not in (None, intent.model_dump(mode="json")):
        return None
    stored = await meet_db.get_result(db, user_id=user_id, run_id=last.id)
    if stored is None or not stored.plan:
        return None
    plan = SourcingPlan.model_validate(stored.plan)
    if plan.too_vague:
        return None
    rounds = MeetCounts.model_validate(stored.counts).rounds
    start = people_search.next_round(plan, rounds - 1)
    if start is None:
        raise AS_WIDE_AS_IT_GETS
    return {"start_round": start, "plan": plan.model_dump(mode="json"), "find_more": True}


async def start_run(
    db: AsyncSession,
    *,
    user_id: UUID,
    goal_id: UUID,
    intent: MeetPeopleIntent,
    find_more: bool = False,
) -> PipelineRun:
    """One search per goal at a time: a second start returns the run in
    flight, unless it asks for something else, which is refused rather than
    silently dropped. The run keeps its own copy of the goal's words."""
    active = await pipeline_run_db.find_active_run(db, user_id=user_id, goal_id=goal_id, kind=KIND)
    if active is not None:
        running = (active.params or {}).get("intent")
        if running is not None and running != intent.model_dump(mode="json"):
            raise SEARCH_RUNNING
        return active
    params = await run_params(
        db, user_id=user_id, goal_id=goal_id, intent=intent, find_more=find_more
    )
    return await goal_runs.start_goal_run(
        db, user_id=user_id, goal_id=goal_id, kind=KIND, params=params
    )


async def run_params(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, intent: MeetPeopleIntent, find_more: bool
) -> dict[str, Any]:
    """What a new run records: its own copy of the words, and where Find more goes on from."""
    params: dict[str, Any] = {"intent": intent.model_dump(mode="json"), "since": _now().isoformat()}
    if find_more:
        params |= await _find_more_params(db, user_id=user_id, goal_id=goal_id, intent=intent) or {}
    return params


async def load_start(db: AsyncSession, *, user_id: UUID, run_id: UUID) -> RunStart:
    """The run's own copy of the goal's words. A run started from the goal
    alone (onboarding, the goal runs route) has none: the goal's intent then."""
    run = await pipeline_run_db.get_pipeline_run(db, user_id=user_id, run_id=run_id)
    if run is None or run.kind != KIND:
        raise MeetRunNotFound()
    params = run.params or {}
    saved = params.get("intent")
    if saved is None:
        if run.goal_id is None:
            raise MeetRunNotFound()
        goal = await goals_service.get_goal(db, user_id=user_id, goal_id=run.goal_id)
        saved = goal.intent
    plan = params.get("plan")
    return RunStart(
        intent=MeetPeopleIntent.model_validate(saved),
        start_round=int(params.get("start_round") or 0),
        plan=SourcingPlan.model_validate(plan) if plan else None,
        find_more=bool(params.get("find_more")),
    )


async def stop_run(db: AsyncSession, *, user_id: UUID, run: PipelineRun, keep: bool) -> None:
    """Asks a pending or running search to stop. A finished one, or one whose
    results are already saved, is left as it is."""
    if run.kind != KIND or run.goal_id is None:
        raise MeetRunNotFound()
    if run.status not in ("pending", "running"):
        return
    if await meet_db.get_result(db, user_id=user_id, run_id=run.id) is not None:
        return
    mode = "keep" if keep else "discard"
    await pipeline_run_db.merge_params(db, user_id=user_id, run_id=run.id, values={"stop": mode})
    # No worker has it yet, so there is nothing to wait for.
    await pipeline_run_db.complete_pending(db, user_id=user_id, run_id=run.id)
    await db.refresh(run)


async def load_intent(db: AsyncSession, *, user_id: UUID, run_id: UUID) -> MeetPeopleIntent:
    return (await load_start(db, user_id=user_id, run_id=run_id)).intent


def _now() -> datetime:
    return datetime.now(UTC)


def _since(run: PipelineRun) -> datetime:
    """When the run began, on the same clock as people's first_found_at."""
    try:
        return datetime.fromisoformat((run.params or {})["since"])
    except (KeyError, TypeError, ValueError):
        return run.created_at


def _is_new(person: Person, run: PipelineRun) -> bool:
    """First found by this run, not found again."""
    return (
        person.run_id == run.id
        and person.first_found_at is not None
        and person.first_found_at >= _since(run)
    )


async def _goal_runs(db: AsyncSession, *, user_id: UUID, goal_id: UUID) -> list[PipelineRun]:
    """The goal's searches, newest first by when each began."""
    runs = await pipeline_run_db.list_runs(
        db, user_id=user_id, goal_id=goal_id, kind=KIND, limit=MAX_GOAL_RUNS
    )
    return sorted(runs, key=_since, reverse=True)


async def _latest(db: AsyncSession, *, user_id: UUID, goal_id: UUID) -> PipelineRun | None:
    runs = await _goal_runs(db, user_id=user_id, goal_id=goal_id)
    return runs[0] if runs else None


def _intent(run: PipelineRun) -> MeetRunIntent | None:
    saved = (run.params or {}).get("intent")
    if not saved:
        return None
    return MeetRunIntent(who=saved.get("who") or "", where=list(saved.get("where") or []))


async def _progress(run: PipelineRun) -> list:
    try:
        redis = arq_pool.get_arq_pool()
    except RuntimeError:
        return []
    return await progress.read(redis, run.id)


async def _preview(run: PipelineRun) -> list[MeetPreviewPerson]:
    if run.status not in ("pending", "running"):
        return []
    try:
        redis = arq_pool.get_arq_pool()
    except RuntimeError:
        return []
    return await preview.read(redis, run.id)


async def read_run(db: AsyncSession, *, user_id: UUID, run: PipelineRun) -> MeetPeopleRun:
    if run.kind != KIND or run.goal_id is None:
        raise MeetRunNotFound()
    stored = await meet_db.get_result(db, user_id=user_id, run_id=run.id)
    people = await meet_db.run_people(db, user_id=user_id, goal_id=run.goal_id, run_id=run.id)
    steps = await pipeline_step_db.list_steps(db, pipeline_run_id=run.id)
    live = await _progress(run)
    if stored:
        counts = MeetCounts.model_validate(stored.counts)
    else:
        counts = MeetCounts(
            searched=progress.totals(live, "searches"),
            pages_read=progress.totals(live, "pages_read"),
        )
    plan = (stored.plan or {}) if stored else {}
    needs_detail = bool(plan.get("too_vague"))
    few = run.status == "completed" and len(people) < FEW
    extra = await views.beside(
        db, user_id=user_id, goal_id=run.goal_id, people=[p for p, _ in people]
    )
    shown = _ordered(
        views.person_view(p, s, extra, is_new=_is_new(p, run))
        for p, s in people
        if not extra.hidden(p)
    )
    return MeetPeopleRun(
        run_id=run.id,
        status=run.status,
        step=steps[-1].step_name if steps else None,
        started_at=run.started_at,
        finished_at=run.finished_at,
        counts=counts,
        people=shown,
        notes=list(stored.notes) if stored else [],
        needs_detail=needs_detail,
        widen_prompts=list(plan.get("widen_prompts") or []) if (few or needs_detail) else [],
        refine_options=[RefineOption.model_validate(o) for o in plan.get("refine_options") or []],
        error=run.error,
        error_code=run.error_code,
        progress=live,
        preview=await _preview(run),
        intent=_intent(run),
        stop=(run.params or {}).get("stop"),
        no_new_people=(
            run.status == "completed"
            and not needs_detail
            and not (run.params or {}).get("stop")
            and not any(p.is_new for p in shown)
        ),
    )


async def one_person(db: AsyncSession, *, person: Person) -> MeetPerson:
    """One person as the lists show them."""
    sources = await evidence_db.person_sources(db, user_id=person.user_id, person_id=person.id)
    extra = await views.beside(db, user_id=person.user_id, goal_id=person.goal_id, people=[person])
    runs = await _goal_runs(db, user_id=person.user_id, goal_id=person.goal_id)
    return views.person_view(person, sources, extra, is_new=bool(runs) and _is_new(person, runs[0]))


def _ordered(people: Iterable[MeetPerson]) -> list[MeetPerson]:
    return sorted(people, key=lambda p: views.order(p.rank, p.fit, p.name))


def _acting(person: Person) -> bool:
    return person.stage != meet_db.STARTING_STAGE or person.outcome is not None


def _day(when: datetime | None) -> str:
    return when.date().isoformat() if when else ""


async def goal_people(db: AsyncSession, *, user_id: UUID, goal_id: UUID) -> MeetGoalPeople:
    """Every person the goal's searches found. People the user acts on come
    in in_progress; the rest by search, the newest first, earlier searches
    with the same words on the same day together."""
    runs = await _goal_runs(db, user_id=user_id, goal_id=goal_id)
    latest = runs[0] if runs else None
    people = await meet_db.goal_people(db, user_id=user_id, goal_id=goal_id)
    by_run: dict[UUID | None, list[MeetPerson]] = {}
    extra = await views.beside(db, user_id=user_id, goal_id=goal_id, people=[p for p, _ in people])
    people = [(p, s) for p, s in people if not extra.hidden(p)]
    await describe.queue(user_id=user_id, goal_id=goal_id, people=[p for p, _ in people])
    result = MeetGoalPeople(total=len(people))
    views_by_id = {
        p.id: views.person_view(p, s, extra, is_new=latest is not None and _is_new(p, latest))
        for p, s in people
    }
    by_id = {p.id: p for p, _ in people}
    for shown in _ordered(views_by_id.values()):
        person = by_id[shown.id]
        if _acting(person):
            result.in_progress.append(shown)
        else:
            by_run.setdefault(person.run_id, []).append(shown)
    if latest is not None:
        result.current = MeetSearchGroup(
            run_ids=[latest.id],
            intent=_intent(latest),
            started_at=latest.started_at or latest.created_at,
            people=by_run.pop(latest.id, []),
        )
    groups: dict[tuple[str, tuple[str, ...], str], MeetSearchGroup] = {}
    for run in runs[1:]:
        found = by_run.pop(run.id, [])
        if not found:
            continue
        intent = _intent(run)
        when = run.started_at or run.created_at
        key = (intent.who if intent else "", tuple(intent.where) if intent else (), _day(when))
        group = groups.setdefault(key, MeetSearchGroup(intent=intent, started_at=when))
        group.run_ids.append(run.id)
        group.people += found
    result.earlier = list(groups.values())
    # People whose search is gone or too old to list.
    rest = [p for found in by_run.values() for p in found]
    if rest:
        result.earlier.append(MeetSearchGroup(people=rest))
    return result
