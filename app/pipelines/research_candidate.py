"""Node: one candidate researched via the existing per-domain pipeline, run
once per candidate through LangGraph's Send fan-out. Nothing about
services.research.run_research changes - this is a thin wrapper around it."""

from __future__ import annotations

from typing import Any

from app.db.session import async_session_factory
from app.pipelines.state import ResearchCandidateInput, ResearchedCandidate
from app.pipelines.step_logging import logged_step
from app.services.research import run_research


@logged_step("research_candidate")
async def _research_candidate(state: ResearchCandidateInput) -> dict[str, Any]:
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
