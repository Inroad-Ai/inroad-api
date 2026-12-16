"""Node: stores the people, their sources and the run's counts in one
transaction."""

from __future__ import annotations

from typing import Any

from app.pipelines.meet_people.db import meet_people as meet_db
from app.pipelines.meet_people.graph.state import MeetPeopleState
from app.pipelines.meet_people.schemas.meet import MeetCounts
from app.pipelines.meet_people.services.runs import FEW
from app.pipelines.step_logging import logged_step

FEW_NOTE = "We found {count} {people}. Try a wider place or more roles to find more."
# Sourcing's note for one round; wrong once another round found people.
_ROUND_NONE_KEPT = "No person passed the checks in this round."


@logged_step("save")
async def save(state: MeetPeopleState) -> dict[str, Any]:
    notes = [n for n in state.notes if not (state.people and n == _ROUND_NONE_KEPT)]
    if not state.needs_detail and len(state.people) < FEW:
        count = len(state.people)
        notes.append(FEW_NOTE.format(count=count, people="person" if count == 1 else "people"))
    counts = MeetCounts(
        searched=state.usage.get("olostep_searches", 0),
        pages_read=state.usage.get("olostep_reads", 0),
        candidates=state.candidates_seen,
        kept=len(state.people),
        removed=state.removed,
        olostep_credits=state.usage.get("olostep_credits", 0),
        llm_calls=state.usage.get("llm_calls", 0),
        team_pages_empty=state.team_pages_empty,
        rounds=state.round + 1,
    )
    await meet_db.save_run(
        state.db,
        user_id=state.user_id,
        goal_id=state.goal_id,
        run_id=state.pipeline_run_id,
        people=state.people,
        plan=state.plan.model_dump(mode="json") if state.plan else None,
        counts=counts.model_dump(mode="json"),
        notes=notes,
    )
    return {"notes": notes}
