"""Wires the founder customers nodes in order. A new step is a node module
added here between the two it belongs to."""

from __future__ import annotations

from langgraph.graph import END, START, StateGraph

from app.pipelines.founder_customers.graph.find_buyers import find_buyers
from app.pipelines.founder_customers.graph.find_emails import find_emails
from app.pipelines.founder_customers.graph.save_result import save_result
from app.pipelines.founder_customers.graph.send_search_brief import send_search_brief
from app.pipelines.founder_customers.graph.state import FounderCustomersState
from app.pipelines.founder_customers.graph.wait_for_search import wait_for_search


def build_founder_customers_graph():
    graph = StateGraph(FounderCustomersState)

    graph.add_node("send_search_brief", send_search_brief)
    graph.add_node("wait_for_search", wait_for_search)
    graph.add_node("find_buyers", find_buyers)
    graph.add_node("find_emails", find_emails)
    graph.add_node("save_result", save_result)

    graph.add_edge(START, "send_search_brief")
    graph.add_edge("send_search_brief", "wait_for_search")
    graph.add_edge("wait_for_search", "find_buyers")
    graph.add_edge("find_buyers", "find_emails")
    graph.add_edge("find_emails", "save_result")
    graph.add_edge("save_result", END)

    return graph.compile()
