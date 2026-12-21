"""People a research session read about, saved to the goal's people with the
page and words that name them."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.goals import service as goals_service
from app.pipelines.meet_people.db import meet_people as meet_db
from app.pipelines.meet_people.schemas.meet import Candidate
from app.pipelines.meet_people.schemas.sourcing import SourcingPersonSource
from app.schemas.agents import PeopleFoundIn


async def save_found(db: AsyncSession, *, user_id: UUID, goal_id: UUID, body: PeopleFoundIn) -> int:
    await goals_service.get_goal(db, user_id=user_id, goal_id=goal_id)
    people = [
        Candidate(
            name=p.name,
            title=p.title,
            org=p.org,
            why=p.why,
            found_by=["agents"],
            sources=[SourcingPersonSource(url=p.url, kind="web_page", quote=p.quote)],
        )
        for p in body.people
    ]
    saved = await meet_db.save_found(db, user_id=user_id, goal_id=goal_id, people=people)
    await db.commit()
    return saved
