"""A job search handed to inroad-agents, as two stages agents starts and
follows: the search (this service's own discovery, index and fit rules) and
then saving and researching what fit. Each stage is a job on the match
graph's own nodes, with the candidates kept in Redis between stages, so an
agent run finds exactly what the fixed pipeline would."""

from __future__ import annotations

import json
import logging
from typing import Any
from uuid import UUID

from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.arq_pool import get_arq_pool
from app.core.errors import AppError
from app.core.rate_limit_policies import MATCH_PER_USER
from app.db import pipeline_run as pipeline_run_db
from app.goals import service as goals_service
from app.journeys.job_seeker import service as job_seeker_service
from app.journeys.job_seeker.schemas import JobSeekerIntent
from app.models.pipeline_run import PipelineRun
from app.pipelines.build_search_queries import build_search_queries
from app.pipelines.company_match_graph import build_save_and_research_graph, match_provider
from app.pipelines.discover_candidates import discover_candidates
from app.pipelines.state import CompanyMatchState, MatchCandidate
from app.services import agent_runs, match_widen

logger = logging.getLogger(__name__)

KIND = "company_match"
AGENTS = agent_runs.AGENTS
STAGES = ("search", "save")
JOB = "job_seeker_agent_stage_job"
# Longer than a run's own time limit; read only while the run goes.
_TTL_SECONDS = 6 * 60 * 60
# What agents shows of the search before it saves: the best few, no reasons text.
_PREVIEW = 5

UNKNOWN_STAGE = AppError("unknown_job_search_stage", "No such job search stage.", status_code=422)
NOT_A_JOB_SEARCH = AppError(
    "not_a_job_search", "Only a job search goal runs a job search.", status_code=422
)
SEARCH_IN_PROGRESS = AppError(
    "match_in_progress", "A search for this goal is already running.", status_code=409
)
_NOTHING_KEPT = AppError("job_search_missing", "Run the search stage first.", status_code=409)
_NO_ROLES = AppError(
    "no_target_roles",
    "Add the job titles you want in your profile, then look again.",
    status_code=422,
)


class _Kept(BaseModel):
    candidates: list[MatchCandidate] = Field(default_factory=list)
    spares: list[MatchCandidate] = Field(default_factory=list)


def _result_key(run_id: UUID) -> str:
    return f"inroad:job-seeker-agent:{run_id}:result"


def _status_key(run_id: UUID, stage: str) -> str:
    return f"inroad:job-seeker-agent:{run_id}:{stage}"


async def _set_status(run_id: UUID, stage: str, **fields: Any) -> None:
    await get_arq_pool().set(_status_key(run_id, stage), json.dumps(fields), ex=_TTL_SECONDS)


async def _kept(run_id: UUID) -> _Kept | None:
    raw = await get_arq_pool().get(_result_key(run_id))
    return _Kept.model_validate_json(raw) if raw else None


async def open_run(db: AsyncSession, *, user_id: UUID, goal_id: UUID) -> PipelineRun:
    """A match run agents works on itself, for a search it was asked to start
    (Ask Introlee, the daily review): the same run the web reads, already
    handed off. The run agents already has is returned again."""
    goal = await goals_service.get_goal(db, user_id=user_id, goal_id=goal_id)
    if goal.journey != "job_seeker":
        raise NOT_A_JOB_SEARCH
    if goal.status != "active":
        # 422, not 409: agents reads 409 as "a search is already running".
        raise AppError("goal_not_active", "Resume this goal before running it.", status_code=422)
    active = await pipeline_run_db.find_active_run(db, user_id=user_id, goal_id=goal_id, kind=KIND)
    if active is not None:
        if active.handed_off_to == AGENTS and active.status == "running":
            return active
        raise SEARCH_IN_PROGRESS
    await job_seeker_service.refresh_if_default(db, user_id=user_id, goal_id=goal_id)
    return await agent_runs.open_handed_off(
        db, user_id=user_id, goal_id=goal_id, kind=KIND, quota=MATCH_PER_USER
    )


async def start(*, user_id: UUID, run_id: UUID, stage: str) -> None:
    if stage not in STAGES:
        raise UNKNOWN_STAGE
    await _set_status(run_id, stage, status="queued")
    await get_arq_pool().enqueue_job(
        JOB, str(run_id), str(user_id), stage, _job_id=f"job-search-stage:{run_id}:{stage}"
    )


async def status(*, run_id: UUID, stage: str) -> dict[str, Any]:
    if stage not in STAGES:
        raise UNKNOWN_STAGE
    raw = await get_arq_pool().get(_status_key(run_id, stage))
    return json.loads(raw) if raw else {"status": "not_started"}


def _preview(candidates: list[MatchCandidate]) -> list[dict[str, Any]]:
    return [
        {"domain": c.domain, "role": c.matched_role_title, "fit_score": c.fit_score}
        for c in candidates[:_PREVIEW]
    ]


async def _state(db: AsyncSession, *, user_id: UUID, run: PipelineRun) -> CompanyMatchState:
    assert run.goal_id is not None
    goal = await goals_service.get_goal(db, user_id=user_id, goal_id=run.goal_id)
    profile = JobSeekerIntent.model_validate(goal.intent)
    if not profile.target_roles:
        raise _NO_ROLES
    widen = match_widen.asked(run.params)
    return CompanyMatchState(
        db=db,
        provider=match_provider(),
        pipeline_run_id=run.id,
        user_id=user_id,
        goal_id=goal.id,
        profile=match_widen.profile_for(profile, widen),
        widen=widen,
    )


async def run_stage(db: AsyncSession, *, user_id: UUID, run_id: UUID, stage: str) -> None:
    """The stage's nodes on the run. A failure is recorded for agents to read;
    it decides how the run ends."""
    await _set_status(run_id, stage, status="running")
    try:
        run = await pipeline_run_db.get_pipeline_run(db, user_id=user_id, run_id=run_id)
        if run is None or run.handed_off_to != AGENTS or run.status != "running":
            raise AppError("run_not_handed_off", "This run is not agents' to work on.")
        state = await _state(db, user_id=user_id, run=run)
        if stage == "search":
            state = state.model_copy(update=await build_search_queries(state))
            state = state.model_copy(update=await discover_candidates(state))
            kept = _Kept(candidates=state.candidates, spares=state.spare_candidates)
            await get_arq_pool().set(_result_key(run_id), kept.model_dump_json(), ex=_TTL_SECONDS)
            await _set_status(
                run_id,
                stage,
                status="done",
                counts={"candidates": len(kept.candidates)},
                preview=_preview(kept.candidates),
            )
            return
        found = await _kept(run_id)
        if found is None:
            raise _NOTHING_KEPT
        state = state.model_copy(
            update={"candidates": found.candidates, "spare_candidates": found.spares}
        )
        result = await build_save_and_research_graph().ainvoke(state)
        await _set_status(
            run_id,
            stage,
            status="done",
            counts={
                "saved": len(result.get("saved_company_ids") or []),
                "researched": len(result.get("researched_company_ids") or []),
            },
        )
    except Exception as exc:
        logger.warning("job search agent stage %s failed: %s", stage, type(exc).__name__)
        code = exc.code if isinstance(exc, AppError) else "stage_failed"
        await _set_status(run_id, stage, status="failed", error=code)
