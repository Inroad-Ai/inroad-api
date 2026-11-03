"""arq job for the company-match pipeline. Thin: the shared lifecycle in
pipeline_job.py claims and finishes the run, the graph and its nodes hold
the business logic and their own step logging."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.llm.provider import get_llm_provider
from app.core.settings import settings
from app.jobs.pipeline_job import run_pipeline_job
from app.pipelines.company_match_graph import build_company_match_graph
from app.pipelines.state import CompanyMatchState, ProfileSnapshot
from app.services.llm_usage import UsageRecordingProvider
from app.services.profile import get_profile


def _profile_snapshot(profile: Any) -> ProfileSnapshot:
    resume = profile.resume_parsed_json or {}
    return ProfileSnapshot(
        target_roles=profile.target_roles,
        work_preference=profile.work_preference,
        location=profile.location,
        skills=resume.get("skills") or [],
        work_history=resume.get("work_history") or [],
        projects=resume.get("projects") or [],
        summary=resume.get("summary"),
    )


def _provider_if_needed():
    """Only the legacy backends make model calls in this graph."""
    if settings.match_discovery_backend == "sourcing" and settings.research_backend == "sourcing":
        return None
    return get_llm_provider()


async def match_companies(ctx: dict[str, Any], run_id: str, user_id: str) -> None:
    async def work(db: AsyncSession) -> None:
        profile = await get_profile(db, user_id=UUID(user_id))
        provider = _provider_if_needed()
        state = CompanyMatchState(
            db=db,
            provider=(
                UsageRecordingProvider(
                    provider,
                    db=db,
                    user_id=UUID(user_id),
                    purpose="company_match",
                )
                if provider is not None
                else None
            ),
            pipeline_run_id=UUID(run_id),
            user_id=UUID(user_id),
            profile=_profile_snapshot(profile),
        )
        await build_company_match_graph().ainvoke(state)

    await run_pipeline_job("match_companies", UUID(run_id), work)
