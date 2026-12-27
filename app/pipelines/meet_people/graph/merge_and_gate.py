"""Node: merges this round's people with those kept so far, then the checks
(services/gates.py). The people kept so far are saved for this run without
a fit, so the user sees them while scoring and emails go on. Then the graph
widens or goes on to scoring."""

from __future__ import annotations

from collections import Counter
from typing import Any

from app.db import send_guard as send_guard_db
from app.pipelines.meet_people.db import meet_people as meet_db
from app.pipelines.meet_people.graph.state import MeetPeopleState
from app.pipelines.meet_people.schemas.meet import Candidate, NearMiss
from app.pipelines.meet_people.services import choosing, gates, just_missed, people_search
from app.pipelines.meet_people.services import stop as stop_requests
from app.pipelines.step_logging import logged_step

ENOUGH = 5


@logged_step("merge_and_gate")
async def merge_and_gate(state: MeetPeopleState) -> dict[str, Any]:
    removed: Counter[str] = Counter(state.removed)
    stop = await stop_requests.mode(state.db, user_id=state.user_id, run_id=state.pipeline_run_id)
    if stop == "discard":
        return {"stop": stop, "people": [], "round_people": []}

    async def is_blocked(email: str | None, domain: str | None) -> bool:
        return await send_guard_db.is_blocked(
            state.db, user_id=state.user_id, email=email or "", domain=domain or ""
        )

    merged = gates.dedupe([*state.people, *state.round_people], removed)
    rules = await choosing.rules(state.db, user_id=state.user_id, goal_id=state.goal_id)
    over_limit: list[Candidate] = []
    kept = await gates.gate(
        merged,
        known=state.known,
        is_blocked=is_blocked,
        removed=removed,
        leave_out_titles=rules.leave_out_titles,
        over_limit=over_limit,
    )
    missed = state.missed + [
        NearMiss(reason=just_missed.FULL, person=p)
        for p in over_limit
        if state.plan is not None and just_missed.right_role(p, state.intent, state.plan)
    ]
    await meet_db.save_preview(
        state.db,
        user_id=state.user_id,
        goal_id=state.goal_id,
        run_id=state.pipeline_run_id,
        people=kept,
    )
    return {
        "stop": stop,
        "people": kept,
        "round_people": [],
        "removed": dict(removed),
        "missed": missed,
    }


def _next_round(state: MeetPeopleState) -> int | None:
    assert state.plan is not None
    return people_search.next_round(state.plan, state.round)


def widen_or_score(state: MeetPeopleState) -> str:
    """Another, wider round when too few people passed and a wider round would
    search something new; a repeat of the same searches finds nobody new.
    Never padded."""
    if state.stop or state.needs_detail or state.plan is None or state.plan.too_vague:
        return "score"
    if len(state.people) < ENOUGH and _next_round(state) is not None:
        return "next_round"
    return "score"


async def next_round(state: MeetPeopleState) -> dict[str, Any]:
    return {"round": _next_round(state), "search": None}
