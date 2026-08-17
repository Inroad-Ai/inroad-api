"""Wires the company-match nodes together. Imports node functions, defines
no logic inline - build_search_queries -> discover_candidates -> [fan out
one research_candidate per candidate] -> save_matches."""

from __future__ import annotations

from langgraph.graph import END, START, StateGraph
from langgraph.types import Send

from app.pipelines.build_search_queries import build_search_queries
from app.pipelines.discover_candidates import discover_candidates
from app.pipelines.research_candidate import research_candidate
from app.pipelines.save_matches import save_matches
from app.pipelines.state import CompanyMatchState


def _fan_out_to_candidates(state: CompanyMatchState) -> list[Send] | str:
    """No candidates today is a normal outcome (see project-overview.md
    phase 16), not a failure - routes straight to save_matches, which
    handles an empty researched list by saving nothing."""
    if not state.candidates:
        return "save_matches"
    # No db in the payload: research_candidate opens its own session, since
    # Send runs every branch concurrently and one AsyncSession can't be
    # shared across them.
    return [
        Send(
            "research_candidate",
            {
                "provider": state.provider,
                "pipeline_run_id": state.pipeline_run_id,
                "candidate": candidate,
            },
        )
        for candidate in state.candidates
    ]


def build_company_match_graph():
    graph = StateGraph(CompanyMatchState)

    graph.add_node("build_search_queries", build_search_queries)
    graph.add_node("discover_candidates", discover_candidates)
    graph.add_node("research_candidate", research_candidate)
    graph.add_node("save_matches", save_matches)

    graph.add_edge(START, "build_search_queries")
    graph.add_edge("build_search_queries", "discover_candidates")
    graph.add_conditional_edges(
        "discover_candidates", _fan_out_to_candidates, ["research_candidate", "save_matches"]
    )
    graph.add_edge("research_candidate", "save_matches")
    graph.add_edge("save_matches", END)

    return graph.compile()
