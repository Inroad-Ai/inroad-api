"""arq job: works out a person's saved job scores again after they change their
profile or a rating, or when a new search starts."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from app.db import companies as companies_db
from app.db.session import async_session_factory
from app.services import match_rescore


async def rescore_matches(ctx: dict[str, Any], user_id: str, goal_id: str | None) -> int:
    owner = UUID(user_id)
    async with async_session_factory() as db:
        goals = (
            [UUID(goal_id)] if goal_id else await companies_db.goals_with_matches(db, user_id=owner)
        )
        return sum(
            [await match_rescore.rescore_goal(db, user_id=owner, goal_id=goal) for goal in goals]
        )
