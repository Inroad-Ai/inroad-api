"""People a research session read about, saved to the goal's people with the
page and words that name them."""

from __future__ import annotations

from collections import Counter
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.db import send_guard as send_guard_db
from app.goals import service as goals_service
from app.pipelines.meet_people.db import meet_people as meet_db
from app.pipelines.meet_people.schemas.meet import Candidate
from app.pipelines.meet_people.schemas.sourcing import SourcingPersonSource
from app.pipelines.meet_people.services import gates
from app.schemas.agents import PeopleFoundIn


async def save_found(db: AsyncSession, *, user_id: UUID, goal_id: UUID, body: PeopleFoundIn) -> int:
    await goals_service.get_goal(db, user_id=user_id, goal_id=goal_id)
    people = [
        Candidate(
            name=p.name,
            title=p.title,
            org=p.org,
            org_domain=p.org_domain.lower() if p.org_domain else None,
            why=p.why,
            found_by=["agents"],
            sources=[SourcingPersonSource(url=p.url, kind="web_page", quote=p.quote)],
        )
        for p in body.people
    ]
    # Same rules as a search: the page's words must name the person, and anyone the
    # goal already holds, turned down or never to be contacted is left out.
    people = [p for p in people if gates.names_person(p.name, p.sources[0].quote)]
    held = {
        gates.norm_name(name)
        for name, _ in await meet_db.goal_people_names(db, user_id=user_id, goal_id=goal_id)
    }
    people = [p for p in people if gates.norm_name(p.name) not in held]

    async def is_blocked(email: str | None, domain: str | None) -> bool:
        return await send_guard_db.is_blocked(
            db, user_id=user_id, email=email or "", domain=domain or ""
        )

    kept = await gates.gate(
        gates.dedupe(people, Counter()), known={}, is_blocked=is_blocked, removed=Counter()
    )
    saved = await meet_db.save_found(db, user_id=user_id, goal_id=goal_id, people=kept)
    await db.commit()
    return saved
