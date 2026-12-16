"""Node: sends the round's brief to sourcing. No user id, name or email
crosses. Before round 0 it works out who to skip."""

from __future__ import annotations

from typing import Any

from app.db import users as users_db
from app.pipelines.meet_people.db import meet_people as meet_db
from app.pipelines.meet_people.graph.state import MeetPeopleState
from app.pipelines.meet_people.services import gates, people_search
from app.pipelines.step_logging import logged_step


@logged_step("send_brief")
async def send_brief(state: MeetPeopleState) -> dict[str, Any]:
    updates: dict[str, Any] = {}
    if state.round == 0:
        names = await meet_db.goal_people_names(
            state.db, user_id=state.user_id, goal_id=state.goal_id
        )
        known = {gates.norm_name(name): dismissed for name, dismissed in names}
        user = await users_db.get_user_by_id(state.db, user_id=state.user_id)
        domain = people_search.own_domain(user.email if user else None)
        updates = {
            "known": known,
            "skip_names": [name for name, dismissed in names if dismissed],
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
