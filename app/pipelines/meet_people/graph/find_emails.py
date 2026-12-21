"""Node: work emails for the top 5, in the user's own enrichment accounts."""

from __future__ import annotations

from collections import Counter
from typing import Any

from app.pipelines.meet_people.graph.state import MeetPeopleState
from app.pipelines.meet_people.services import emails
from app.pipelines.step_logging import logged_step
from app.services.connectors import enrichment, enrichment_budget


@logged_step("find_emails")
async def find_emails(state: MeetPeopleState) -> dict[str, Any]:
    if not state.people or state.stop:
        return {}

    async def count_lookup() -> None:
        await enrichment_budget.spend_lookup(state.db, user_id=state.user_id)

    removed: Counter[str] = Counter(state.removed)
    notes = list(state.notes)
    people = await emails.add_emails(
        state.people,
        credentials=await enrichment.resolve_credentials(state.db, user_id=state.user_id),
        before_lookup=count_lookup,
        removed=removed,
        notes=notes,
    )
    return {"people": people, "removed": dict(removed), "notes": notes}
