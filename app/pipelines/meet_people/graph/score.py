"""Node: AI 3 scores each person's fit and writes one line on why, with the
user's own model when they set one for drafting (llm_resolver)."""

from __future__ import annotations

import logging
from collections import Counter
from typing import Any

from app.db import profiles as profiles_db
from app.pipelines.meet_people.graph.state import MeetPeopleState
from app.pipelines.meet_people.services import choosing, common_ground, ranking, scoring
from app.pipelines.step_logging import logged_step
from app.services import llm_resolver

logger = logging.getLogger(__name__)

# The user's model choice for writing to people covers judging who to write to.
PURPOSE = "outreach_draft"


@logged_step("score")
async def score(state: MeetPeopleState) -> dict[str, Any]:
    if not state.people or state.stop == "discard":
        return {}
    removed: Counter[str] = Counter(state.removed)
    notes = list(state.notes)
    resolved = None
    try:
        resolved = await llm_resolver.resolve_provider(
            state.db, user_id=state.user_id, purpose=PURPOSE
        )
    except Exception as exc:  # noqa: BLE001 - a rejected key falls back to code scoring
        logger.warning("meet people scoring model unavailable: %s", type(exc).__name__)
    profile = await profiles_db.get_profile_by_user_id(state.db, user_id=state.user_id)
    try:
        people = await scoring.score(
            resolved.provider if resolved else None,
            state.intent,
            state.people,
            state.plan,
            removed,
            notes,
            # Stopped by hand: they saw these people, so none is dropped for a low fit.
            keep_all=state.stop == "keep",
            me=common_ground.profile_facts(profile),
        )
    finally:
        if resolved is not None:
            await resolved.aclose()
    # The user's weights set the order, so their top people get the email lookups.
    rules = await choosing.rules(state.db, user_id=state.user_id, goal_id=state.goal_id)
    for person in people:
        person.rank = ranking.rank(
            rules.weights,
            [c.model_dump() for c in person.fit_breakdown],
            open_to_talk=person.open_to_talk is not None,
            can_help=any(c.kind == "you_can_help" for c in person.common_ground),
        )
    people.sort(key=lambda p: (-(p.rank or 0), -(p.fit or 0)))
    return {"people": people, "removed": dict(removed), "notes": notes}
