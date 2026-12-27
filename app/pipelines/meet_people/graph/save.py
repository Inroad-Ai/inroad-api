"""Node: stores the people, their sources and the run's counts in one
transaction, with plain notes: team pages that gave nobody, and why people
were left out."""

from __future__ import annotations

from typing import Any

from app.pipelines.meet_people.core.errors import PeopleSearchWebDown
from app.pipelines.meet_people.db import meet_people as meet_db
from app.pipelines.meet_people.graph.state import MeetPeopleState
from app.pipelines.meet_people.schemas.meet import MeetCounts
from app.pipelines.meet_people.services import just_missed
from app.pipelines.meet_people.services import stop as stop_requests
from app.pipelines.meet_people.services.runs import FEW
from app.pipelines.step_logging import logged_step

FEW_NOTE = "We found {count} {people}. Try a wider place or more roles to find more."
# Sourcing's note for one round; wrong once another round found people.
_ROUND_NONE_KEPT = "No person passed the checks in this round."
MAX_REMOVED_NOTES = 3
# Sourcing's notes when the web was not searched at all.
WEB_DOWN_NOTES = (
    "Web search did not answer this time.",
    "The web was not searched, because web search is not set up.",
)
# Why people were left out, in plain words, most useful first. (one, many)
REMOVED_NOTES = {
    "role_does_not_fit": (
        "1 person was left out because their job title did not match what you asked for.",
        "{n} people were left out because their job title did not match what you asked for.",
    ),
    "low_fit": (
        "1 person was left out because they were a weak match.",
        "{n} people were left out because they were a weak match.",
    ),
    "left_out_title": (
        "1 person was left out because you asked to leave out their job title.",
        "{n} people were left out because you asked to leave out their job title.",
    ),
    "already_saved": (
        "1 person was already in your list.",
        "{n} people were already in your list.",
    ),
    "dismissed": (
        "1 person you turned down was left out.",
        "{n} people you turned down were left out.",
    ),
}


def _plural(n: int, one: str, many: str) -> str:
    return one if n == 1 else many.format(n=n)


def team_page_notes(empty: int, failed: int) -> list[str]:
    """One line each for the whole run, never one per round."""
    notes = []
    if empty:
        notes.append(
            _plural(
                empty,
                "We could not read people from 1 company website.",
                "We could not read people from {n} company websites.",
            )
        )
    if failed:
        notes.append(
            _plural(
                failed,
                "1 company website could not be reached this time.",
                "{n} company websites could not be reached this time.",
            )
        )
    return notes


def removed_notes(removed: dict[str, int]) -> list[str]:
    notes = [
        _plural(removed[reason], *texts)
        for reason, texts in REMOVED_NOTES.items()
        if removed.get(reason, 0) > 0
    ]
    return notes[:MAX_REMOVED_NOTES]


def _plan_with_options(state: MeetPeopleState) -> dict[str, Any] | None:
    """The plan sourcing made, with this run's refine options kept beside it."""
    plan = state.plan.model_dump(mode="json") if state.plan else {}
    if state.refine_options:
        plan["refine_options"] = state.refine_options
    return plan or None


@logged_step("save")
async def save(state: MeetPeopleState) -> dict[str, Any]:
    stop = await stop_requests.mode(state.db, user_id=state.user_id, run_id=state.pipeline_run_id)
    people = [] if stop == "discard" else state.people
    if stop:
        notes = [stop_requests.DISCARDED_NOTE if stop == "discard" else stop_requests.KEPT_NOTE]
    else:
        if not people and any(n in WEB_DOWN_NOTES for n in state.notes):
            raise PeopleSearchWebDown()
        notes = [n for n in state.notes if not (people and n == _ROUND_NONE_KEPT)]
        notes += team_page_notes(state.team_pages_empty, state.team_pages_failed)
        notes += removed_notes(state.removed)
        if not state.needs_detail and len(people) < FEW:
            count = len(people)
            word = "person" if count == 1 else "people"
            notes.append(FEW_NOTE.format(count=count, people=word))
    counts = MeetCounts(
        searched=state.usage.get("olostep_searches", 0),
        pages_read=state.usage.get("olostep_reads", 0),
        candidates=state.candidates_seen,
        kept=len(people),
        removed=state.removed,
        olostep_credits=state.usage.get("olostep_credits", 0),
        llm_calls=state.usage.get("llm_calls", 0),
        team_pages_empty=state.team_pages_empty,
        team_pages_failed=state.team_pages_failed,
        rounds=state.round + 1,
    )
    await meet_db.save_run(
        state.db,
        user_id=state.user_id,
        goal_id=state.goal_id,
        run_id=state.pipeline_run_id,
        people=people,
        plan=_plan_with_options(state),
        counts=counts.model_dump(mode="json"),
        notes=notes,
        just_missed=[] if stop else just_missed.stored(state.missed),
    )
    return {"notes": notes}
