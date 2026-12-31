"""Node: waits for sourcing to finish the search and turns its answer into
the founder result. The customers found so far are kept for the run on the
way, so the founder sees them before the result is saved."""

from __future__ import annotations

import logging
from typing import Any

from app.pipelines.founder_customers.graph.state import FounderCustomersState
from app.pipelines.founder_customers.schemas.founder import (
    Competitor,
    Customer,
    Investor,
)
from app.pipelines.founder_customers.services import (
    founder_progress,
    founder_runs,
    founder_search,
    live_customers,
    search_stop,
)
from app.pipelines.step_logging import logged_step

logger = logging.getLogger(__name__)


@logged_step("wait_for_search")
async def wait_for_search(state: FounderCustomersState) -> dict[str, Any]:
    assert state.search is not None
    limit = await founder_runs.load_limit(
        state.db, user_id=state.user_id, run_id=state.pipeline_run_id
    )

    async def keep(events: list[dict[str, Any]]) -> None:
        try:
            await founder_progress.save(state.pipeline_run_id, events)
        except Exception:  # noqa: BLE001 - progress is a view; the search goes on without it
            logger.warning("founder search progress not saved", exc_info=True)

    async def show(customers: list[Customer]) -> None:
        try:
            await live_customers.save(state.pipeline_run_id, founder_search.best(customers, limit))
        except Exception:  # noqa: BLE001 - a view only; the saved result follows
            logger.warning("founder live customers not saved", exc_info=True)

    async def show_market(competitors: list[Competitor], investors: list[Investor]) -> None:
        try:
            await live_customers.save_market(state.pipeline_run_id, competitors, investors)
        except Exception:  # noqa: BLE001 - a view only; the saved result follows
            logger.warning("founder live market not saved", exc_info=True)

    async def check() -> None:
        await search_stop.ensure_not_stopped(state.db, state.pipeline_run_id)

    try:
        search = await founder_search.wait_for_search(
            state.sourcing,
            state.search,
            on_progress=keep,
            on_customers=show,
            on_read=check,
            on_market=show_market,
        )
    except search_stop.SearchStopped:
        await founder_search.cancel(state.sourcing, state.search.id)
        raise
    result = founder_search.to_result(search)
    # Cut before anybody is looked up, so nothing is spent on companies left behind.
    result = result.model_copy(update={"customers": founder_search.best(result.customers, limit)})
    # Finding people and emails comes next; the founder sees the list meanwhile.
    await live_customers.show(state.pipeline_run_id, result)
    return {"search": search, "result": result}
