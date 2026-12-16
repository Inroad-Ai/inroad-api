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


def _wider(round_: int, plan) -> bool:
    """Whether sourcing would search anything new in this round. Round 1 moves
    to the second place; round 2 also searches by the role synonyms."""
    if round_ == 1:
        return len(plan.places) > 1
    return round_ == 2 and (len(plan.places) > 1 or bool(plan.role_synonyms))


def _next_round(state: MeetPeopleState) -> int | None:
    assert state.plan is not None
    return next((r for r in range(state.round + 1, LAST_ROUND + 1) if _wider(r, state.plan)), None)


def widen_or_score(state: MeetPeopleState) -> str:
    """Another, wider round when too few people passed and a wider round would
    search something new; a repeat of the same searches finds nobody new.
    Never padded."""
    if state.needs_detail or state.plan is None or state.plan.too_vague:
        return "score"
    if len(state.people) < ENOUGH and _next_round(state) is not None:
        return "next_round"
    return "score"


async def next_round(state: MeetPeopleState) -> dict[str, Any]:
    return {"round": _next_round(state), "search": None}
