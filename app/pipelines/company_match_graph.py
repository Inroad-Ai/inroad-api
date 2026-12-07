"""Wires the company-match nodes together. Imports node functions, defines
no logic inline - build_search_queries -> discover_candidates ->
save_matches. Research is not part of the run: the person starts it on the
companies they care about (single or batch research endpoints)."""

from __future__ import annotations

from langgraph.graph import END, START, StateGraph

from app.pipelines.build_search_queries import build_search_queries
from app.pipelines.discover_candidates import discover_candidates
from app.pipelines.save_matches import save_matches
from app.pipelines.state import CompanyMatchState


def build_company_match_graph():
    graph = StateGraph(CompanyMatchState)

    graph.add_node("build_search_queries", build_search_queries)
    graph.add_node("discover_candidates", discover_candidates)
    graph.add_node("save_matches", save_matches)

    graph.add_edge(START, "build_search_queries")
    graph.add_edge("build_search_queries", "discover_candidates")
    graph.add_edge("discover_candidates", "save_matches")
    graph.add_edge("save_matches", END)

    return graph.compile()
