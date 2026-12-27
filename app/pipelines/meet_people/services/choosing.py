"""Reads and changes a goal's choosing rules. A change re-orders everyone
already saved at once; people left out under the old search are not brought
back, because they were never saved."""

from __future__ import annotations

from dataclasses import dataclass, field
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.person import Person
from app.pipelines.meet_people.db import meet_people as meet_db
from app.pipelines.meet_people.db import preferences as preferences_db
from app.pipelines.meet_people.schemas.goal import Choosing, ChoosingIn, Weights
from app.pipelines.meet_people.schemas.meet import Candidate
from app.pipelines.meet_people.services import ranking


@dataclass
class Rules:
    weights: Weights = field(default_factory=Weights)
    leave_out_titles: list[str] = field(default_factory=list)

    def rank_checks(self, person: Candidate) -> int | None:
        """The rank of someone not saved yet."""
        return ranking.rank(
            self.weights,
            [c.model_dump() for c in person.fit_breakdown],
            open_to_talk=person.open_to_talk is not None,
            can_help=any(c.kind == "you_can_help" for c in person.common_ground),
        )

    def rank(self, person: Person) -> int | None:
        return ranking.rank(
            self.weights,
            person.fit_breakdown or [],
            open_to_talk=bool(person.open_to_talk),
            can_help=any(c.get("kind") == "you_can_help" for c in person.common_ground or []),
        )


async def rules(db: AsyncSession, *, user_id: UUID, goal_id: UUID) -> Rules:
    row = await preferences_db.get_preferences(db, user_id=user_id, goal_id=goal_id)
    if row is None:
        return Rules()
    return Rules(Weights(**(row.weights or {})), list(row.leave_out_titles or []))


def _out(current: Rules) -> Choosing:
    return Choosing(weights=current.weights, leave_out_titles=current.leave_out_titles)


async def read(db: AsyncSession, *, user_id: UUID, goal_id: UUID) -> Choosing:
    return _out(await rules(db, user_id=user_id, goal_id=goal_id))


async def change(db: AsyncSession, *, user_id: UUID, goal_id: UUID, body: ChoosingIn) -> Choosing:
    current = await rules(db, user_id=user_id, goal_id=goal_id)
    if body.weights is not None:
        current.weights = current.weights.model_copy(
            update=body.weights.model_dump(exclude_none=True)
        )
    if body.leave_out_titles is not None:
        current.leave_out_titles = body.leave_out_titles
    await preferences_db.save_preferences(
        db,
        user_id=user_id,
        goal_id=goal_id,
        values={
            "weights": current.weights.model_dump(),
            "leave_out_titles": current.leave_out_titles,
        },
    )
    people = await meet_db.goal_people(db, user_id=user_id, goal_id=goal_id)
    await preferences_db.set_ranks(
        db, user_id=user_id, ranks={p.id: current.rank(p) for p, _ in people}
    )
    await db.commit()
    return _out(current)
