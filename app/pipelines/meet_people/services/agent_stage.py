"""A meet people search handed to inroad-agents: a run agents can open, one
"search" stage it starts and follows, and the status it reads. The stage is
the same graph the queued job runs, so stop, progress and preview work as they do."""

from __future__ import annotations

import json
import logging
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.arq_pool import get_arq_pool
from app.core.errors import AppError
from app.core.rate_limit_policies import MEET_PEOPLE_RUN_PER_USER
from app.db import pipeline_run as pipeline_run_db
from app.goals import service as goals_service
from app.jobs.pipeline_job import failure_of
from app.journeys.meet_people.schemas import MeetPeopleIntent
from app.models.goal import Goal
from app.models.pipeline_run import PipelineRun
from app.pipelines.meet_people.services import runs, search_run
from app.services import agent_runs

logger = logging.getLogger(__name__)

AGENTS = agent_runs.AGENTS
JOB = "meet_people_agent_stage_job"
_TTL_SECONDS = 6 * 60 * 60
_NOT_MEET_PEOPLE = AppError(
    "not_a_meet_people_goal", "Only a meet people goal searches for people.", status_code=422
)
_NO_ONE_NAMED = AppError(
    "who_to_meet_missing", "Say who to look for on this goal.", status_code=422
)
_NOT_ACTIVE = AppError("goal_not_active", "Resume this goal before running it.", status_code=422)


def _status_key(run_id: UUID) -> str:
    return f"inroad:meet-people-agent:{run_id}:search"


async def _set_status(run_id: UUID, **fields: Any) -> None:
    await get_arq_pool().set(_status_key(run_id), json.dumps(fields), ex=_TTL_SECONDS)


def _words(goal: Goal, words: MeetPeopleIntent | None) -> MeetPeopleIntent:
    """Who to look for: a meet people goal says it itself. A general goal does not, so
    agents works it out from what the person wants."""
    if goal.journey == "meet_people":
        return MeetPeopleIntent.model_validate(goal.intent)
    if goal.journey != "general":
        raise _NOT_MEET_PEOPLE
    if words is None:
        raise _NO_ONE_NAMED
    return words


async def open_run(
    db: AsyncSession,
    *,
    user_id: UUID,
    goal_id: UUID,
    find_more: bool = False,
    words: MeetPeopleIntent | None = None,
) -> PipelineRun:
    """A search agents runs itself, already handed off. The one agents already
    has is returned again; another running search, or one on a general goal for
    someone else, is refused."""
    goal = await goals_service.get_goal(db, user_id=user_id, goal_id=goal_id)
    intent = _words(goal, words)
    if goal.status != "active":
        raise _NOT_ACTIVE
    active = await pipeline_run_db.find_active_run(
        db, user_id=user_id, goal_id=goal_id, kind=runs.KIND
    )
    if active is not None:
        same = goal.journey == "meet_people" or (active.params or {}).get(
            "intent"
        ) == intent.model_dump(mode="json")
        if active.handed_off_to == AGENTS and active.status == "running" and same:
            return active
        raise runs.SEARCH_RUNNING
    params = await runs.run_params(
        db,
        user_id=user_id,
        goal_id=goal_id,
        intent=intent,
        find_more=find_more,
    )
    return await agent_runs.open_handed_off(
        db,
        user_id=user_id,
        goal_id=goal_id,
        kind=runs.KIND,
        quota=MEET_PEOPLE_RUN_PER_USER,
        params=params,
    )


async def start(*, user_id: UUID, run_id: UUID) -> None:
    await _set_status(run_id, status="queued")
    await get_arq_pool().enqueue_job(
        JOB, str(run_id), str(user_id), _job_id=f"meet-people-stage:{run_id}"
    )


async def status(*, run_id: UUID) -> dict[str, Any]:
    raw = await get_arq_pool().get(_status_key(run_id))
    return json.loads(raw) if raw else {"status": "not_started"}


async def run_stage(db: AsyncSession, redis: Any, *, user_id: UUID, run_id: UUID) -> None:
    """A failure is recorded for agents to read; it decides how the run ends."""
    run_id = UUID(str(run_id))
    await _set_status(run_id, status="running")
    try:
        run = await pipeline_run_db.get_pipeline_run(db, user_id=user_id, run_id=run_id)
        if run is None or run.handed_off_to != AGENTS or run.status != "running":
            raise AppError("run_not_handed_off", "This run is not agents' to work on.")
        assert run.goal_id is not None
        start = await runs.load_start(db, user_id=user_id, run_id=run_id)
        await search_run.search(
            db, user_id=user_id, goal_id=run.goal_id, run_id=run_id, start=start, redis=redis
        )
        found = await runs.read_run(db, user_id=user_id, run=run)
        await _set_status(
            run_id,
            status="done",
            counts={
                "people": len(found.people),
                "new": sum(p.is_new for p in found.people),
                "with_email": sum(bool(p.email) for p in found.people),
            },
        )
    except Exception as exc:
        logger.warning("meet people agent stage failed: %s", type(exc).__name__)
        code, message = failure_of(exc)
        await _set_status(run_id, status="failed", error=code, message=message)
