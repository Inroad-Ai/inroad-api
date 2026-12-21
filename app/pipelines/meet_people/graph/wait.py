"""Node: waits for sourcing's search and takes its people, plan and usage.
Sourcing's progress is kept as it comes, so the run read can show it."""

from __future__ import annotations

from typing import Any

from app.pipelines.meet_people.graph.state import MeetPeopleState
from app.pipelines.meet_people.schemas.sourcing import SourcingPeopleSearch
from app.pipelines.meet_people.services import people_search, preview, progress
from app.pipelines.step_logging import logged_step


@logged_step("wait")
async def wait(state: MeetPeopleState) -> dict[str, Any]:
    assert state.search is not None

    async def keep_progress(read: SourcingPeopleSearch) -> None:
        await progress.store(state.redis, state.pipeline_run_id, read.progress)
        found = read.people if read.is_terminal else read.partial_people
        shown = preview.build(state.people, found)
        await preview.store(state.redis, state.pipeline_run_id, shown)

    search = await people_search.wait(state.sourcing, state.search, on_read=keep_progress)
    await keep_progress(search)
    usage = dict(state.usage)
    people_search.add_usage(usage, search.usage)
    removed = dict(state.removed)
    for reason, count in search.removed.items():
        removed[reason] = removed.get(reason, 0) + int(count)
    return {
        "search": search,
        "plan": state.plan or search.plan,
        "needs_detail": search.needs_detail,
        "round_people": people_search.candidates(search),
        "candidates_seen": state.candidates_seen + len(search.people),
        "removed": removed,
        "notes": [*state.notes, *(n for n in search.notes if n not in state.notes)],
        "usage": usage,
    }
