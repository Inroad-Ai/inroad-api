"""Wires the company-match nodes together. Imports node functions, defines
no logic inline - build_search_queries -> discover_candidates ->
save_matches -> [fan out one research_candidate per saved company]."""

from __future__ import annotations

from langgraph.graph import END, START, StateGraph
from langgraph.types import Send

from app.core.settings import settings as api_settings
from app.pipelines.build_search_queries import build_search_queries
from app.pipelines.discover_candidates import discover_candidates
from app.pipelines.research_candidate import research_candidate
from app.pipelines.research_pool import ResearchPool
from app.pipelines.save_matches import save_matches
from app.pipelines.state import CompanyMatchState


def _fan_out_to_research(state: CompanyMatchState) -> list[Send] | str:
    """No candidates is a normal outcome, not a failure: the run just ends."""
    if not state.saved_company_ids:
        return END
    # No db in the payload: research_candidate opens its own session, since
    # Send runs every branch concurrently and one AsyncSession can't be
    # shared across them.
    pool = ResearchPool(
        limit=api_settings.match_research_concurrency, spares=state.spare_candidates
    )
    return [
        Send(
            "research_candidate",
            {
                "provider": state.provider,
                "pipeline_run_id": state.pipeline_run_id,
                "user_id": state.user_id,
                "goal_id": state.goal_id,
                "company_id": company_id,
                "candidate": candidate,
                "pool": pool,
            },
        )
        for candidate, company_id in zip(state.candidates, state.saved_company_ids, strict=True)
    ]


def build_company_match_graph():
    graph = StateGraph(CompanyMatchState)

    graph.add_node("build_search_queries", build_search_queries)
    graph.add_node("discover_candidates", discover_candidates)
    graph.add_node("save_matches", save_matches)
    graph.add_node("research_candidate", research_candidate)

    graph.add_edge(START, "build_search_queries")
    graph.add_edge("build_search_queries", "discover_candidates")
    graph.add_edge("discover_candidates", "save_matches")
    graph.add_conditional_edges("save_matches", _fan_out_to_research, ["research_candidate", END])
    graph.add_edge("research_candidate", END)

    return graph.compile()
