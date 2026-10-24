"""arq job for the company-match pipeline. Thin: claims the pipeline_runs
row, invokes the graph, lets the graph's own node-level logging handle the
rest - business logic lives one layer down, in the graph and its nodes."""

from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

from app.core.llm.provider import get_llm_provider
from app.core.settings import settings
from app.db import pipeline_run as pipeline_run_db
from app.db.session import async_session_factory
from app.pipelines.company_match_graph import build_company_match_graph
from app.pipelines.state import CompanyMatchState, ProfileSnapshot
from app.services.profile import get_profile

logger = logging.getLogger(__name__)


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
    """Takes the pipeline_runs id the router already created, not a bare
    user_id, so an arq retry of this exact job resumes/no-ops against the
    same row instead of creating a second run - see claim_run."""
    async with async_session_factory() as db:
        claimed = await pipeline_run_db.claim_run(db, run_id=UUID(run_id))
        if not claimed:
            # Already running or finished: a retried invocation of this same
            # job, not a new request. No-op rather than running the graph
            # twice - the actual idempotency guarantee, not just a comment.
            return

        try:
            profile = await get_profile(db, user_id=UUID(user_id))
            graph = build_company_match_graph()
            state = CompanyMatchState(
                db=db,
                provider=_provider_if_needed(),
                pipeline_run_id=UUID(run_id),
                user_id=UUID(user_id),
                profile=_profile_snapshot(profile),
            )
            await graph.ainvoke(state)
        except Exception as exc:  # noqa: BLE001 - recorded on the run, then re-raised
            logger.exception("match_companies failed for run %s", run_id)
            # A node's own failed flush can leave this session's transaction
            # unusable - writing the failure status through it directly can
            # raise PendingRollbackError and mask the real error, leaving
            # the run stuck in "running" forever. A fresh session
            # guarantees a clean connection to record the failure instead
            # of depending on the poisoned one recovering.
            async with async_session_factory() as failure_db:
                await pipeline_run_db.mark_finished(
                    failure_db,
                    run_id=UUID(run_id),
                    status="failed",
                    error=f"{type(exc).__name__}: {exc}",
                )
            raise
        else:
            await pipeline_run_db.mark_finished(db, run_id=UUID(run_id), status="completed")
