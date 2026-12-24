"""Node: sends the product brief to sourcing, with the customers earlier
searches already found so it looks for new ones. No user id crosses."""

from __future__ import annotations

from typing import Any

from app.pipelines.founder_customers.graph.state import FounderCustomersState
from app.pipelines.founder_customers.services import founder_runs, founder_search
from app.pipelines.step_logging import logged_step


@logged_step("send_search_brief")
async def send_search_brief(state: FounderCustomersState) -> dict[str, Any]:
    known = await founder_runs.already_found(
        state.db, user_id=state.user_id, run_id=state.pipeline_run_id
    )
    search = await founder_search.start_search(
        state.sourcing, state.profile, run_id=state.pipeline_run_id, already_found=known
    )
    return {"search": search}
