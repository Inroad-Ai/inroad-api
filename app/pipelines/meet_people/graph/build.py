"""Wires the meet people nodes. After the checks the graph either widens
(another round, from send_brief) or goes on to scoring."""

from __future__ import annotations

from langgraph.graph import END, START, StateGraph

from app.pipelines.meet_people.graph.find_emails import find_emails
from app.pipelines.meet_people.graph.merge_and_gate import (
    merge_and_gate,
    next_round,
    widen_or_score,
)
from app.pipelines.meet_people.graph.refine import refine
from app.pipelines.meet_people.graph.save import save
from app.pipelines.meet_people.graph.score import score
from app.pipelines.meet_people.graph.send_brief import send_brief
from app.pipelines.meet_people.graph.state import MeetPeopleState
from app.pipelines.meet_people.graph.team_pages import team_pages
from app.pipelines.meet_people.graph.wait import wait


def build_meet_people_graph():
    graph = StateGraph(MeetPeopleState)

    graph.add_node("send_brief", send_brief)
    graph.add_node("wait", wait)
    graph.add_node("team_pages", team_pages)
    graph.add_node("merge_and_gate", merge_and_gate)
    graph.add_node("next_round", next_round)
    graph.add_node("score", score)
    graph.add_node("find_emails", find_emails)
    graph.add_node("refine", refine)
    graph.add_node("save", save)

    graph.add_edge(START, "send_brief")
    graph.add_edge("send_brief", "wait")
    graph.add_edge("wait", "team_pages")
    graph.add_edge("team_pages", "merge_and_gate")
    graph.add_conditional_edges(
        "merge_and_gate", widen_or_score, {"next_round": "next_round", "score": "score"}
    )
    graph.add_edge("next_round", "send_brief")
    graph.add_edge("score", "find_emails")
    graph.add_edge("find_emails", "refine")
    graph.add_edge("refine", "save")
    graph.add_edge("save", END)

    return graph.compile()
