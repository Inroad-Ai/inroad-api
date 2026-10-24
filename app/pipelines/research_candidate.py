"""Node: one candidate researched via the existing per-domain pipeline, run
once per candidate through LangGraph's Send fan-out. Nothing about
services.research.run_research changes - this is a thin wrapper around it."""

from __future__ import annotations

import logging
from typing import Any

from app.core.settings import settings
from app.db.session import async_session_factory
from app.pipelines.state import ResearchCandidateInput, ResearchedCandidate
from app.pipelines.step_logging import logged_step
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
            return {"researched": []}
    else:
        dossier = await run_research(state.candidate.domain, provider=state.provider)
    return {"researched": [ResearchedCandidate(candidate=state.candidate, dossier=dossier)]}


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
        return await _research_candidate(state)
