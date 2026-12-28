"""Node: names a person to write to at the best customers."""

from __future__ import annotations

from typing import Any

from app.pipelines.founder_customers.graph.state import FounderCustomersState
from app.pipelines.founder_customers.services import buyers, search_stop
from app.pipelines.step_logging import logged_step


@logged_step("find_buyers")
async def find_buyers(state: FounderCustomersState) -> dict[str, Any]:
    assert state.result is not None
    await search_stop.ensure_not_stopped(state.db, state.pipeline_run_id)
    result = await buyers.add_buyers(state.sourcing, state.result, state.profile)
    return {"result": result}
