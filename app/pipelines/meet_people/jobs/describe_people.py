from __future__ import annotations

from typing import Any
from uuid import UUID

from app.db.session import async_session_factory
from app.pipelines.meet_people.services import describe


async def describe_people_job(ctx: dict[str, Any], user_id: str, goal_id: str) -> None:
    async with async_session_factory() as db:
        await describe.run(db, user_id=UUID(user_id), goal_id=UUID(goal_id))
