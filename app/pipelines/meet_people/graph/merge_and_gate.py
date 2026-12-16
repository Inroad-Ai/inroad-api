"""Node: merges this round's people with those kept so far, then the checks
(services/gates.py). Then the graph widens or goes on to scoring."""

from __future__ import annotations

from collections import Counter
from typing import Any

from app.db import send_guard as send_guard_db
from app.pipelines.meet_people.graph.state import MeetPeopleState
from app.pipelines.meet_people.services import gates
from app.pipelines.step_logging import logged_step

ENOUGH = 5
LAST_ROUND = 2


@logged_step("merge_and_gate")
async def merge_and_gate(state: MeetPeopleState) -> dict[str, Any]:
    removed: Counter[str] = Counter(state.removed)

    async def is_blocked(email: str | None, domain: str | None) -> bool:
        return await send_guard_db.is_blocked(
            state.db, user_id=state.user_id, email=email or "", domain=domain or ""
        )

    merged = gates.dedupe([*state.people, *state.round_people], removed)
    kept = await gates.gate(merged, known=state.known, is_blocked=is_blocked, removed=removed)
    return {"people": kept, "round_people": [], "removed": dict(removed)}


def widen_or_score(state: MeetPeopleState) -> str:
    """Another, wider round when too few people passed. Never padded."""
    if state.needs_detail or state.plan is None or state.plan.too_vague:
        return "score"
    if len(state.people) < ENOUGH and state.round < LAST_ROUND:
        return "next_round"
    return "score"


async def next_round(state: MeetPeopleState) -> dict[str, Any]:
    return {"round": state.round + 1, "search": None}
