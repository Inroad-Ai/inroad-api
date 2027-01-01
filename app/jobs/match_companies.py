"""arq job for the company-match pipeline. Thin: the shared lifecycle in
pipeline_job.py claims and finishes the run, the graph and its nodes hold
the business logic and their own step logging."""

from __future__ import annotations

from contextlib import suppress
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.db import pipeline_run as pipeline_run_db
from app.db.session import async_session_factory
from app.goals import service as goals_service
from app.jobs.pipeline_job import HANDED_OFF, run_pipeline_job
from app.journeys.job_seeker.schemas import JobSeekerIntent
from app.pipelines.company_match_graph import build_company_match_graph, match_provider
from app.pipelines.job_seeker.services import agent_search
from app.pipelines.state import CompanyMatchState
from app.services import agent_handoff, match_ready_email, match_widen, run_stop
from app.services import matching as matching_service


def _provider_if_needed():
    return match_provider()


async def match_companies(ctx: dict[str, Any], run_id: str, user_id: str, goal_id: str) -> None:
    async def work(db: AsyncSession) -> object:
        goal = await goals_service.get_goal(db, user_id=UUID(user_id), goal_id=UUID(goal_id))
        if agent_handoff.enabled():
            return await agent_handoff.hand_off(
                db,
                run_id=UUID(run_id),
                user_id=UUID(user_id),
                goal_id=goal.id,
                journey=goal.journey,
                kind="company_match",
            )
        profile = JobSeekerIntent.model_validate(goal.intent)
        if not profile.target_roles:
            raise AppError(
                "no_target_roles",
                "Add the job titles you want in your profile, then look again.",
                status_code=422,
            )
        run = await pipeline_run_db.get_pipeline_run(db, user_id=UUID(user_id), run_id=UUID(run_id))
        widen = match_widen.asked(run.params if run else None)
        state = CompanyMatchState(
            db=db,
            provider=_provider_if_needed(),
            pipeline_run_id=UUID(run_id),
            user_id=UUID(user_id),
            goal_id=goal.id,
            profile=match_widen.profile_for(profile, widen),
            widen=widen,
        )
        with suppress(run_stop.SearchStopped):
            await build_company_match_graph().ainvoke(state)
        # A stopped run has already ended: HANDED_OFF leaves its row as it is.
        if await run_stop.is_stopped(db, state.pipeline_run_id):
            return HANDED_OFF
        result = await matching_service.get_match_run(
            db, user_id=UUID(user_id), goal_id=goal.id, run_id=UUID(run_id)
        )
        await match_ready_email.send_if_first(
            db,
            user_id=UUID(user_id),
            goal_id=goal.id,
            run_id=UUID(run_id),
            ready=result.researched_company_ids,
        )

    await run_pipeline_job("match_companies", UUID(run_id), work)


async def job_seeker_agent_stage_job(
    ctx: dict[str, Any], run_id: str, user_id: str, stage: str
) -> None:
    """One stage of a job search handed to inroad-agents; agents reads its status."""
    async with async_session_factory() as db:
        await agent_search.run_stage(db, user_id=UUID(user_id), run_id=UUID(run_id), stage=stage)
