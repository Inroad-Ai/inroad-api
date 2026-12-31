"""Node: names the people to write to at the best customers, and reads each
company's home page for its icon, social pages and place at the same time."""

from __future__ import annotations

import asyncio
from typing import Any

from app.pipelines.founder_customers.graph.state import FounderCustomersState
from app.pipelines.founder_customers.services import (
    buyers,
    company_pages,
    live_customers,
    search_stop,
)
from app.pipelines.step_logging import logged_step


@logged_step("find_buyers")
async def find_buyers(state: FounderCustomersState) -> dict[str, Any]:
    assert state.result is not None
    await search_stop.ensure_not_stopped(state.db, state.pipeline_run_id)
    result, facts, competitors = await asyncio.gather(
        buyers.add_buyers(state.sourcing, state.result, state.profile),
        company_pages.read_companies(state.result.customers),
        company_pages.read_competitors(state.result.competitors),
    )
    customers = [
        customer.model_copy(update={"facts": facts[position]}) if position in facts else customer
        for position, customer in enumerate(result.customers)
    ]
    result = result.model_copy(update={"customers": customers, "competitors": competitors})
    # The email lookups come next; people and icons are on screen meanwhile.
    await live_customers.show(state.pipeline_run_id, result)
    return {"result": result}
