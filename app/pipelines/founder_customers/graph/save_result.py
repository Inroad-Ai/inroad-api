"""Node: stores the run's final competitors and customers."""

from __future__ import annotations

from typing import Any

from app.pipelines.founder_customers.graph.state import FounderCustomersState
from app.pipelines.founder_customers.services import founder_runs
from app.pipelines.step_logging import logged_step


@logged_step("save_result")
async def save_result(state: FounderCustomersState) -> dict[str, Any]:
    assert state.result is not None
    await founder_runs.save_result(
        state.db, user_id=state.user_id, run_id=state.pipeline_run_id, result=state.result
    )
    return {}
