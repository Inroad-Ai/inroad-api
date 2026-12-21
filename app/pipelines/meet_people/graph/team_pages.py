"""Node: reads the team pages of the companies sourcing found but did not
read itself, at most 5 a round, each company once per run. Empty and failed
pages are totalled across rounds and noted once at save."""

from __future__ import annotations

from typing import Any

from app.pipelines.meet_people.graph.state import MeetPeopleState
from app.pipelines.meet_people.services.team_pages import read_team_pages
from app.pipelines.step_logging import logged_step


@logged_step("team_pages")
async def team_pages(state: MeetPeopleState) -> dict[str, Any]:
    if state.search is None or state.needs_detail or state.stop:
        return {}
    companies = [
        c
        for c in state.search.companies
        if c.domain not in state.read_domains and not c.team_page_read
    ]
    found = await read_team_pages(
        state.sourcing, companies, state.plan, run_id=state.pipeline_run_id
    )
    removed = dict(state.removed)
    for reason, count in found.removed.items():
        removed[reason] = removed.get(reason, 0) + count
    return {
        "round_people": [*state.round_people, *found.people],
        "read_domains": [*state.read_domains, *(c.domain for c in companies[:5])],
        "candidates_seen": state.candidates_seen + len(found.people),
        "team_pages_empty": state.team_pages_empty + found.empty,
        "team_pages_failed": state.team_pages_failed + found.failed,
        "removed": removed,
        "notes": [*state.notes, *(n for n in found.notes() if n not in state.notes)],
    }
