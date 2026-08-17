"""Node: one candidate researched via the existing per-domain pipeline, run
once per candidate through LangGraph's Send fan-out. Nothing about
services.research.run_research changes - this is a thin wrapper around it."""

from __future__ import annotations

from typing import Any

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
    version, so it's validated here before anything else runs."""
    return await _research_candidate(ResearchCandidateInput.model_validate(raw))
