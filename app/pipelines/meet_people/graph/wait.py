"""Node: waits for sourcing's search and takes its people, plan and usage.
Sourcing's progress is kept as it comes, so the run read can show it."""

from __future__ import annotations

from typing import Any

from app.db import profiles as profiles_db
from app.pipelines.meet_people.graph.state import MeetPeopleState
from app.pipelines.meet_people.schemas.sourcing import SourcingPeopleSearch
from app.pipelines.meet_people.services import (
    choosing,
    common_ground,
    people_search,
    preview,
    progress,
)
from app.pipelines.meet_people.services import stop as stop_requests
from app.pipelines.step_logging import logged_step


class _Leave(Exception):
    """Stops waiting for sourcing and goes on with what was last read."""

    def __init__(self, read: SourcingPeopleSearch) -> None:
        self.read = read


@logged_step("wait")
async def wait(state: MeetPeopleState) -> dict[str, Any]:
    # None when the person stopped the run before this round was sent.
    if state.search is None:
        return {}
    asked: str | None = None
    profile = await profiles_db.get_profile_by_user_id(state.db, user_id=state.user_id)
    me = common_ground.profile_facts(profile)
    rules = await choosing.rules(state.db, user_id=state.user_id, goal_id=state.goal_id)
    before = {
        "searches": state.usage.get("olostep_searches", 0),
        "pages_read": state.usage.get("olostep_reads", 0),
    }

    async def keep_progress(read: SourcingPeopleSearch) -> None:
        await progress.store(state.redis, state.pipeline_run_id, read.progress, before)
        found = read.people if read.is_terminal else read.partial_people
        shown = preview.build(
            state.people,
            found,
            intent=state.intent,
            plan=state.plan or read.plan,
            me=me,
            known=state.known,
            leave_out_titles=rules.leave_out_titles,
        )
        await preview.store(state.redis, state.pipeline_run_id, shown)

    async def on_read(read: SourcingPeopleSearch) -> None:
        nonlocal asked
        await keep_progress(read)
        if read.is_terminal or asked == "discard":
            return
        stop = await stop_requests.mode(
            state.db, user_id=state.user_id, run_id=state.pipeline_run_id
        )
        if stop is None or stop == asked:
            return
        told = await people_search.cancel(state.sourcing, read.id)
        asked = stop
        # Nothing to wait for when the results will be thrown away, or when
        # sourcing cannot be told to stop.
        if stop == "discard" or not told:
            raise _Leave(read)

    try:
        search = await people_search.wait(state.sourcing, state.search, on_read=on_read)
        await keep_progress(search)
    except _Leave as left:
        search = left.read.model_copy(update={"people": left.read.partial_people})
    usage = dict(state.usage)
    people_search.add_usage(usage, search.usage)
    removed = dict(state.removed)
    for reason, count in search.removed.items():
        removed[reason] = removed.get(reason, 0) + int(count)
    return {
        "stop": await stop_requests.mode(
            state.db, user_id=state.user_id, run_id=state.pipeline_run_id
        ),
        "search": search,
        "plan": state.plan or search.plan,
        "needs_detail": search.needs_detail,
        "round_people": people_search.candidates(search),
        "candidates_seen": state.candidates_seen + len(search.people),
        "removed": removed,
        "notes": [*state.notes, *(n for n in search.notes if n not in state.notes)],
        "usage": usage,
    }
