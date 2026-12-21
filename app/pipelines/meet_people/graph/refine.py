"""Node: AI 4 suggests ways to refine the goal, with the user's own model when
they set one for drafting. A failure leaves the options empty."""

from __future__ import annotations

import logging
from typing import Any

from app.pipelines.meet_people.graph.score import PURPOSE
from app.pipelines.meet_people.graph.state import MeetPeopleState
from app.pipelines.meet_people.services import refine as refine_service
from app.pipelines.step_logging import logged_step
from app.services import llm_resolver

logger = logging.getLogger(__name__)


@logged_step("refine")
async def refine(state: MeetPeopleState) -> dict[str, Any]:
    if not state.people or state.stop:
        return {}
    resolved = None
    try:
        resolved = await llm_resolver.resolve_provider(
            state.db, user_id=state.user_id, purpose=PURPOSE
        )
    except Exception as exc:  # noqa: BLE001 - no model, no options
        logger.warning("meet people refine model unavailable: %s", type(exc).__name__)
    try:
        options = await refine_service.suggest(
            resolved.provider if resolved else None, state.intent, state.people
        )
    finally:
        if resolved is not None:
            await resolved.aclose()
    return {"refine_options": [o.model_dump() for o in options]}
