"""Node: looks up the named buyers' email addresses, in the founder's own
Hunter or Apollo account."""

from __future__ import annotations

from typing import Any

from app.pipelines.founder_customers.graph.state import FounderCustomersState
from app.pipelines.founder_customers.schemas.founder import FounderResultBody
from app.pipelines.founder_customers.services import emails, live_customers, search_stop
from app.pipelines.step_logging import logged_step
from app.services.connectors import enrichment, enrichment_budget


@logged_step("find_emails")
async def find_emails(state: FounderCustomersState) -> dict[str, Any]:
    assert state.result is not None
    await search_stop.ensure_not_stopped(state.db, state.pipeline_run_id)

    async def count_lookup() -> None:
        await enrichment_budget.spend_lookup(state.db, user_id=state.user_id)

    async def show(found: FounderResultBody) -> None:
        await live_customers.show(state.pipeline_run_id, found)

    result = await emails.add_emails(
        state.result,
        credentials=await enrichment.resolve_credentials(state.db, user_id=state.user_id),
        before_lookup=count_lookup,
        on_found=show,
    )
    return {"result": result}
