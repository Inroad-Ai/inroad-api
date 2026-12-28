"""Where people would stand under choices the user has not saved. No model call
and nothing written."""

from __future__ import annotations

from dataclasses import replace
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.person import Person
from app.pipelines.meet_people.db import meet_people as meet_db
from app.pipelines.meet_people.schemas.goal import (
    ChoosingPreview,
    ChoosingPreviewIn,
    PreviewLeftOut,
    PreviewPerson,
)
from app.pipelines.meet_people.services import ranking, views


def _ordered(people: list[Person], extra: views.Beside, rank) -> list[Person]:
    """The people on the list under these rules, best first. The id settles ties."""
    shown = [p for p in people if views.listed(p, extra)]
    return sorted(shown, key=lambda p: (*views.order(rank(p), p.fit_score, p.name), str(p.id)))


async def preview(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, body: ChoosingPreviewIn
) -> ChoosingPreview:
    everyone = [p for p, _ in await meet_db.goal_people(db, user_id=user_id, goal_id=goal_id)]
    saved = await views.beside(db, user_id=user_id, goal_id=goal_id, people=everyone)
    sent = replace(saved, rules=saved.rules.changed(body))
    before = _ordered(everyone, saved, saved.rank)
    place = {p.id: n for n, p in enumerate(before, start=1)}
    after = _ordered(everyone, sent, sent.rules.rank)
    return ChoosingPreview(
        people=[
            PreviewPerson(
                person_id=p.id,
                name=p.name,
                # Someone the saved choices leave out comes from after the end.
                before=place.get(p.id, len(before) + 1),
                after=n,
                rank=sent.rules.rank(p),
                rank_before=saved.rank(p),
                new_here=p.id not in place,
                signals=sent.rules.signals(p, saved.rules),
            )
            for n, p in enumerate(after, start=1)
        ],
        left_out=[
            PreviewLeftOut(person_id=p.id, name=p.name, title=p.title)
            for p in everyone
            if sent.hidden(p) and ranking.left_out(p.title, sent.rules.leave_out_titles)
        ],
    )
