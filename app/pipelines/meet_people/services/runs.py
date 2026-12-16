"""A meet people run: started once per goal at a time, read back with the
people it found and how it went."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.db import pipeline_run as pipeline_run_db
from app.db import pipeline_step as pipeline_step_db
from app.goals import runs as goal_runs
from app.goals import service as goals_service
from app.journeys.meet_people.schemas import MeetPeopleIntent
from app.models.pipeline_run import PipelineRun
from app.pipelines.meet_people.core.errors import MeetRunNotFound
from app.pipelines.meet_people.db import meet_people as meet_db
from app.pipelines.meet_people.schemas.meet import MeetCounts, MeetPeopleRun, MeetPerson, MeetSource

KIND = "meet_people_find"
# Fewer than this after the widest round: the user is asked to widen.
FEW = 3


async def start_run(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, intent: MeetPeopleIntent
) -> PipelineRun:
    """One search per goal at a time: a second start returns the run in
    flight. The run keeps its own copy of the goal's words."""
    active = await pipeline_run_db.find_active_run(db, user_id=user_id, goal_id=goal_id, kind=KIND)
    if active is not None:
        return active
    return await goal_runs.start_goal_run(
        db,
        user_id=user_id,
        goal_id=goal_id,
        kind=KIND,
        params={"intent": intent.model_dump(mode="json")},
    )


async def load_intent(db: AsyncSession, *, user_id: UUID, run_id: UUID) -> MeetPeopleIntent:
    """The run's own copy of the goal's words. A run started from the goal
    alone (onboarding, the goal runs route) has none: the goal's intent then."""
    run = await pipeline_run_db.get_pipeline_run(db, user_id=user_id, run_id=run_id)
    if run is None or run.kind != KIND:
        raise MeetRunNotFound()
    saved = (run.params or {}).get("intent")
    if saved is None:
        if run.goal_id is None:
            raise MeetRunNotFound()
        goal = await goals_service.get_goal(db, user_id=user_id, goal_id=run.goal_id)
        saved = goal.intent
    return MeetPeopleIntent.model_validate(saved)


def _person(person, sources) -> MeetPerson:
    return MeetPerson(
        id=person.id,
        name=person.name,
        title=person.title,
        org=person.org_name,
        org_domain=person.org_domain,
        place=person.location,
        links=person.links or {},
        found_by=person.found_by or [],
        fit=person.fit_score,
        why=person.why,
        email=person.email,
        email_status=person.email_status,
        email_provider=person.email_provider,
        stage=person.stage,
        outcome=person.outcome,
        sources=[MeetSource.model_validate(s) for s in sources],
    )


async def read_run(db: AsyncSession, *, user_id: UUID, run: PipelineRun) -> MeetPeopleRun:
    if run.kind != KIND or run.goal_id is None:
        raise MeetRunNotFound()
    stored = await meet_db.get_result(db, user_id=user_id, run_id=run.id)
    people = await meet_db.run_people(db, user_id=user_id, goal_id=run.goal_id, run_id=run.id)
    steps = await pipeline_step_db.list_steps(db, pipeline_run_id=run.id)
    counts = MeetCounts.model_validate(stored.counts) if stored else MeetCounts()
    plan = (stored.plan or {}) if stored else {}
    needs_detail = bool(plan.get("too_vague"))
    few = run.status == "completed" and len(people) < FEW
    return MeetPeopleRun(
        run_id=run.id,
        status=run.status,
        step=steps[-1].step_name if steps else None,
        started_at=run.started_at,
        finished_at=run.finished_at,
        counts=counts,
        people=[_person(p, s) for p, s in people],
        notes=list(stored.notes) if stored else [],
        needs_detail=needs_detail,
        widen_prompts=list(plan.get("widen_prompts") or []) if (few or needs_detail) else [],
        error=run.error,
        error_code=run.error_code,
    )
