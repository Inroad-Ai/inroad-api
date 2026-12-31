"""Node: AI 3 scores each person's fit and writes one line on why, with the
user's own model when they set one for drafting (llm_resolver)."""

from __future__ import annotations

import logging
from collections import Counter
from typing import Any

from app.db import profiles as profiles_db
from app.pipelines.meet_people.graph.state import MeetPeopleState
from app.pipelines.meet_people.schemas.meet import Candidate, NearMiss
from app.pipelines.meet_people.services import (
    choosing,
    common_ground,
    just_missed,
    preview,
    scoring,
)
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
    near: list[Candidate] = []
    me = common_ground.profile_facts(profile)
    # The user's weights set the order, so their top people get the email lookups.
    rules = await choosing.rules(state.db, user_id=state.user_id, goal_id=state.goal_id)

    def in_order(people: list[Candidate]) -> list[Candidate]:
        for person in people:
            person.rank = rules.rank_checks(person)
        return sorted(people, key=lambda p: (-(p.rank or 0), -(p.fit or 0)))

    async def show(kept: list[Candidate], waiting: list[Candidate]) -> None:
        # Nobody checked yet reads the same as before, so the page keeps its first list.
        if kept:
            shown = preview.checked(in_order(kept)) + preview.first_scores(
                waiting, intent=state.intent, plan=state.plan, me=me
            )
            await preview.store(state.redis, state.pipeline_run_id, shown)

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
            me=me,
            near=near,
            on_checked=show,
        )
    finally:
        if resolved is not None:
            await resolved.aclose()
    people = in_order(people)
    await preview.store(state.redis, state.pipeline_run_id, preview.checked(people))
    missed = just_missed.pick(
        state.missed + [NearMiss(reason=just_missed.CLOSE, person=p) for p in near],
        kept=people,
        intent=state.intent,
        plan=state.plan,
        me=me,
    )
    return {"people": people, "removed": dict(removed), "notes": notes, "missed": missed}
