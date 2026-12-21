"""Node: waits for sourcing to finish the search and turns its answer into
the founder result."""

from __future__ import annotations

import logging
from typing import Any

from app.pipelines.founder_customers.graph.state import FounderCustomersState
from app.pipelines.founder_customers.services import founder_progress, founder_search
from app.pipelines.step_logging import logged_step

logger = logging.getLogger(__name__)


@logged_step("wait_for_search")
async def wait_for_search(state: FounderCustomersState) -> dict[str, Any]:
    assert state.search is not None

    async def keep(events: list[dict[str, Any]]) -> None:
        try:
            await founder_progress.save(state.pipeline_run_id, events)
        except Exception:  # noqa: BLE001 - progress is a view; the search goes on without it
            logger.warning("founder search progress not saved", exc_info=True)

    search = await founder_search.wait_for_search(state.sourcing, state.search, on_progress=keep)
    return {"search": search, "result": founder_search.to_result(search)}
