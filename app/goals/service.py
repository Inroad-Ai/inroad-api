from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.analytics import Event, capture
from app.core.errors import AppError
from app.core.settings import settings
from app.goals import db as goals_db
from app.goals import held_sends
from app.goals.schemas import GoalCreate, GoalListOut, GoalOrder, GoalOut, GoalUpdate
from app.journeys.registry import get_journey
from app.models.goal import Goal
from app.services import profile as profile_service

_NOT_FOUND = AppError("goal_not_found", "Goal not found", status_code=404)


def _limit_reached() -> AppError:
    return AppError(
        "goal_limit_reached",
        f"You can have {settings.goals_max_active} active goals. Pause or finish one first.",
        status_code=409,
    )


def validate_intent(journey: str, intent: dict[str, Any]) -> dict[str, Any]:
    """The intent as the journey stores it, or a 422. Public so onboarding can
    check a goal's details before saving anything."""
    spec = get_journey(journey)
    try:
        return spec.intent_model.model_validate(intent).model_dump(mode="json")
    except ValidationError as exc:
        raise AppError(
            "invalid_intent",
            "The goal's details are not valid for this journey.",
            status_code=422,
            details={
                "errors": exc.errors(include_url=False, include_input=False, include_context=False)
            },
        ) from exc


async def _profile_facts(
    db: AsyncSession, *, user_id: UUID, fields: tuple[str, ...]
) -> dict[str, Any]:
    facts = await profile_service.find_snapshot(db, user_id=user_id)
    if facts is None:
        return {}
    dumped = facts.model_dump(mode="json")
    return {name: dumped[name] for name in fields if name in dumped}


async def list_goals(db: AsyncSession, *, user_id: UUID) -> GoalListOut:
    goals = await goals_db.list_goals(db, user_id=user_id)
    return GoalListOut(
        items=[GoalOut.model_validate(goal) for goal in goals], max_active=settings.goals_max_active
    )


async def reorder_goals(db: AsyncSession, *, user_id: UUID, body: GoalOrder) -> GoalListOut:
    await goals_db.set_priorities(db, user_id=user_id, ordered_ids=body.goal_ids)
    return await list_goals(db, user_id=user_id)


async def get_goal(db: AsyncSession, *, user_id: UUID, goal_id: UUID) -> Goal:
    """404 whether the goal is missing or someone else's."""
    goal = await goals_db.get_goal(db, user_id=user_id, goal_id=goal_id)
    if goal is None:
        raise _NOT_FOUND
    return goal


async def create_goal(db: AsyncSession, *, user_id: UUID, body: GoalCreate) -> Goal:
    spec = get_journey(body.journey)
    facts = await _profile_facts(db, user_id=user_id, fields=spec.profile_fields)
    intent = validate_intent(body.journey, {**facts, **body.intent})

    await goals_db.lock_user_goals(db, user_id=user_id)
    if await goals_db.count_active(db, user_id=user_id) >= settings.goals_max_active:
        raise _limit_reached()
    if await goals_db.find_duplicate(db, user_id=user_id, journey=body.journey, title=body.title):
        raise AppError("goal_duplicate", "You already have a goal like this.", status_code=409)
    goal = await goals_db.create_goal(
        db, user_id=user_id, journey=body.journey, title=body.title, intent=intent
    )
    capture(Event.goal_created, user_id=user_id, journey=goal.journey)
    return goal


async def update_goal(db: AsyncSession, *, user_id: UUID, goal_id: UUID, body: GoalUpdate) -> Goal:
    goal = await get_goal(db, user_id=user_id, goal_id=goal_id)
    values: dict[str, Any] = {}
    if body.title is not None and body.title != goal.title:
        if await goals_db.find_duplicate(
            db, user_id=user_id, journey=goal.journey, title=body.title, excluding=goal.id
        ):
            raise AppError("goal_duplicate", "You already have a goal like this.", status_code=409)
        values["title"] = body.title
    if body.intent is not None:
        values["intent"] = validate_intent(goal.journey, {**goal.intent, **body.intent})
        values["intent_version"] = goal.intent_version + 1
    if not values:
        return goal
    updated = await goals_db.update_goal(db, user_id=user_id, goal_id=goal_id, values=values)
    if updated is None:
        raise _NOT_FOUND
    return updated


async def _set_status(db: AsyncSession, *, user_id: UUID, goal_id: UUID, status: str) -> Goal:
    goal = await get_goal(db, user_id=user_id, goal_id=goal_id)
    # Read now: the update below refreshes this same object.
    changed = goal.status != status
    if status == "active" and goal.status != "active":
        await goals_db.lock_user_goals(db, user_id=user_id)
        if await goals_db.count_active(db, user_id=user_id) >= settings.goals_max_active:
            raise _limit_reached()
        await held_sends.release(db, user_id=user_id, goal_id=goal_id, now=datetime.now(UTC))
    updated = await goals_db.update_goal(
        db, user_id=user_id, goal_id=goal_id, values={"status": status}
    )
    if updated is None:
        raise _NOT_FOUND
    if changed:
        capture(Event.goal_status_changed, user_id=user_id, journey=updated.journey, status=status)
    return updated


async def pause_goal(db: AsyncSession, *, user_id: UUID, goal_id: UUID) -> Goal:
    return await _set_status(db, user_id=user_id, goal_id=goal_id, status="paused")


async def resume_goal(db: AsyncSession, *, user_id: UUID, goal_id: UUID) -> Goal:
    return await _set_status(db, user_id=user_id, goal_id=goal_id, status="active")


async def finish_goal(db: AsyncSession, *, user_id: UUID, goal_id: UUID) -> Goal:
    return await _set_status(db, user_id=user_id, goal_id=goal_id, status="done")


async def delete_goal(db: AsyncSession, *, user_id: UUID, goal_id: UUID) -> None:
    if not await goals_db.delete_goal(db, user_id=user_id, goal_id=goal_id):
        raise _NOT_FOUND
