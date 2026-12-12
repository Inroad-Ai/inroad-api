"""Node: one saved match researched via the existing per-domain pipeline and
saved onto its company, run once per company through LangGraph's Send
fan-out. Each company fills in as its own research finishes, independent of
the others."""

from __future__ import annotations

import logging
from contextlib import nullcontext
from typing import Any

from app.core.settings import settings
from app.db.session import async_session_factory
from app.pipelines.state import ResearchCandidateInput
from app.pipelines.step_logging import logged_step
from app.services import companies as companies_service
from app.services.research import run_research
from app.services.sourcing_research import (
    SYSTEMIC_FAILURES,
    SourcingError,
    SourcingResearchFailed,
    research_via_sourcing,
)

logger = logging.getLogger(__name__)


@logged_step("research_candidate")
async def _research_candidate(state: ResearchCandidateInput) -> dict[str, Any]:
    if settings.research_backend == "sourcing":
        # Shared public research: reused when fresh, never per-user data.
        try:
            dossier = await research_via_sourcing(state.candidate.domain)
        except SYSTEMIC_FAILURES:
            raise  # every candidate would fail the same way: fail the run
        except (SourcingError, SourcingResearchFailed) as exc:
            # One unreadable domain drops that candidate, not the whole match.
            logger.warning(
                "candidate research failed for %s: %s", state.candidate.domain, type(exc).__name__
            )
            return {
                "company_id": state.company_id,
                "replaces": state.replaces,
                "researched_company_ids": [],
            }
    else:
        dossier = await run_research(state.candidate.domain, provider=state.provider)
    await companies_service.save_research_result(
        state.db, user_id=state.user_id, goal_id=state.goal_id, dossier=dossier
    )
    report = {
        "domain": dossier.domain,
        "elapsed_ms": dossier.elapsed_ms,
        "stage_ms": dossier.stage_ms,
        "research_reused": dossier.research_reused,
        "provider_usage": [u.model_dump() for u in dossier.provider_usage],
    }
    return {
        "company_id": state.company_id,
        "replaces": state.replaces,
        "researched_company_ids": [state.company_id],
        "research_reports": [report],
    }


async def _research_or_replace(state: ResearchCandidateInput) -> dict[str, Any]:
    """Researches the company; if that fails, the next spare match takes its
    place, so a scan ends with as many researched companies as it can."""
    result = await _research_candidate(state)
    current = state
    while not result["researched_company_ids"] and (
        spare := state.pool.take_spare() if state.pool else None
    ):
        await companies_service.discard_unresearched_match(
            state.db, user_id=state.user_id, goal_id=state.goal_id, company_id=current.company_id
        )
        company = await companies_service.save_matched_company(
            state.db,
            user_id=state.user_id,
            goal_id=state.goal_id,
            domain=spare.domain,
            matched_role_title=spare.matched_role_title,
            matched_role_url=spare.matched_role_url,
            matched_posted_text=spare.matched_posted_text,
        )
        current = state.model_copy(
            update={"company_id": company.id, "candidate": spare, "replaces": current.company_id}
        )
        result = await _research_candidate(current)
    return result


async def research_candidate(raw: dict[str, Any]) -> dict[str, Any]:
    """LangGraph entrypoint for the Send fan-out: raw arrives as a plain
    dict, not validated against a schema by LangGraph itself in this
    version, so it's validated here before anything else runs.

    Opens its own db session rather than reusing the one on the graph's
    main state: Send runs every candidate's branch concurrently, and a
    single AsyncSession is not safe for concurrent use across coroutines -
    each branch needs its own connection for the step-logging writes."""
    async with async_session_factory() as db:
        state = ResearchCandidateInput.model_validate({**raw, "db": db})
        async with state.pool.slot() if state.pool else nullcontext():
            result = await _research_or_replace(state)
        return {
            key: result[key]
            for key in ("researched_company_ids", "research_reports")
            if key in result
        }
