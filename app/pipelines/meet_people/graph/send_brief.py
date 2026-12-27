"""Node: sends the round's brief to sourcing. No user id, name or email
crosses. Before the run's first round it works out who to skip: people the
user turned down or already contacts whose organization is unknown; for Find
more, everyone already in the goal, turned down first."""

from __future__ import annotations

from typing import Any

from app.db import users as users_db
from app.pipelines.meet_people.db import meet_people as meet_db
from app.pipelines.meet_people.graph.state import MeetPeopleState
from app.pipelines.meet_people.services import people_search
from app.pipelines.meet_people.services import stop as stop_requests
from app.pipelines.step_logging import logged_step


@logged_step("send_brief")
async def send_brief(state: MeetPeopleState) -> dict[str, Any]:
    stop = await stop_requests.mode(state.db, user_id=state.user_id, run_id=state.pipeline_run_id)
    if stop:
        return {"stop": stop, "search": None}
    updates: dict[str, Any] = {}
    if state.round == state.start_round:
        known = await meet_db.goal_known(state.db, user_id=state.user_id, goal_id=state.goal_id)
        user = await users_db.get_user_by_id(state.db, user_id=state.user_id)
        domain = people_search.own_domain(user.email if user else None)
        # Sourcing skips by name alone, which would also drop a namesake at
        # another organization. So a first search sends only the names the
        # checks here cannot tell apart; Find more sends everyone, to get new
        # people. Turned down come first, so the cap keeps those.
        skip = [
            k.name
            for k in known
            if state.find_more or (k.status != "saved" and not (k.org or k.domain))
        ]
        updates = {
            "known": known,
            "skip_names": skip[: people_search.MAX_SKIP_NAMES],
            "skip_domains": [domain] if domain else [],
        }
    body = people_search.request(
        state.intent,
        run_id=state.pipeline_run_id,
        round_=state.round,
        plan=state.plan,
        skip_names=updates.get("skip_names", state.skip_names),
        skip_domains=updates.get("skip_domains", state.skip_domains),
    )
    search = await people_search.submit(state.sourcing, body)
    return {**updates, "search": search}
