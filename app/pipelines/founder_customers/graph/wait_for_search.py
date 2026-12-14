"""Node: waits for sourcing to finish the search and turns its answer into
the founder result."""

from __future__ import annotations

from typing import Any

from app.pipelines.founder_customers.graph.state import FounderCustomersState
from app.pipelines.founder_customers.services import founder_search
from app.pipelines.step_logging import logged_step


@logged_step("wait_for_search")
async def wait_for_search(state: FounderCustomersState) -> dict[str, Any]:
    assert state.search is not None
    search = await founder_search.wait_for_search(state.sourcing, state.search)
    return {"search": search, "result": founder_search.to_result(search)}
