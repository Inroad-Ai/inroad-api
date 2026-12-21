"""arq job for the company-match pipeline. Thin: the shared lifecycle in
pipeline_job.py claims and finishes the run, the graph and its nodes hold
the business logic and their own step logging."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.core.llm.provider import get_llm_provider
from app.core.settings import settings
from app.goals import service as goals_service
from app.jobs.pipeline_job import run_pipeline_job
from app.journeys.job_seeker.schemas import JobSeekerIntent
from app.pipelines.company_match_graph import build_company_match_graph
from app.pipelines.state import CompanyMatchState
from app.services import agent_handoff, match_ready_email
from app.services import matching as matching_service


def _provider_if_needed():
    """Only the legacy backends make model calls in this graph."""
    if settings.match_discovery_backend == "sourcing" and settings.research_backend == "sourcing":
        return None
    return get_llm_provider()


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
        state = CompanyMatchState(
            db=db,
            provider=_provider_if_needed(),
            pipeline_run_id=UUID(run_id),
            user_id=UUID(user_id),
            goal_id=goal.id,
            profile=profile,
        )
        await build_company_match_graph().ainvoke(state)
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
