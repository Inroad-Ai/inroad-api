"""What the user shares with each person, and who could point the way to whom.
Worked out from saved facts: no model, no search."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.person import Person
from app.pipelines.meet_people.db import meet_people as meet_db
from app.pipelines.meet_people.models.meet_people import PersonSource
from app.pipelines.meet_people.schemas.goal import (
    ConnectedPerson,
    ConnectionGroup,
    ConnectionPath,
    Connections,
    UnconnectedPerson,
)
from app.pipelines.meet_people.services import views

LABELS = {
    "same_problem": "Same problem",
    "same_place": "Same place",
    "same_school": "Same school",
    "same_work": "Same kind of work",
    "you_can_help": "You can help them",
}
EVENT = "event"


def _events(sources: list[PersonSource]) -> list[str]:
    return [s.url for s in sources if s.kind == EVENT]


def _paths(
    people: list[tuple[Person, list[PersonSource]]], known: set[UUID]
) -> list[ConnectionPath]:
    """One way to each person not yet met: someone met, or who answered, named
    on the same event page. Being on one page is not knowing each other."""
    on_page: dict[str, Person] = {}
    for person, sources in people:
        if person.id in known:
            for url in _events(sources):
                on_page.setdefault(url, person)
    paths = []
    for person, sources in people:
        if person.id in known:
            continue
        url = next((u for u in _events(sources) if u in on_page), None)
        if url is None:
            continue
        via = on_page[url]
        paths.append(
            ConnectionPath(
                to_person_id=person.id,
                to_name=person.name,
                via_person_id=via.id,
                via_name=via.name,
                text=f"{via.name} and {person.name} are on the same event page",
                source_url=url,
            )
        )
    return paths


async def read(db: AsyncSession, *, user_id: UUID, goal_id: UUID) -> Connections:
    everyone = await meet_db.goal_people(db, user_id=user_id, goal_id=goal_id)
    extra = await views.beside(
        db, user_id=user_id, goal_id=goal_id, people=[p for p, _ in everyone]
    )
    people = [
        (p, s)
        for p, s in everyone
        if p.fit_score is not None or p.source == "agents"
        if p.outcome != "wrong_person" and p.stage != "closed" and not extra.hidden(p)
    ]
    people.sort(key=lambda row: views.order(extra.rank(row[0]), row[0].fit_score, row[0].name))
    groups: dict[str, list[ConnectedPerson]] = {kind: [] for kind in LABELS}
    alone = []
    for person, _ in people:
        for shared in person.common_ground or []:
            if shared.get("kind") in groups:
                groups[shared["kind"]].append(
                    ConnectedPerson(
                        person_id=person.id,
                        name=person.name,
                        title=person.title,
                        org=person.org_name,
                        text=shared["text"],
                        yours=shared["yours"],
                        theirs=shared["theirs"],
                    )
                )
        if not person.common_ground:
            alone.append(
                UnconnectedPerson(
                    person_id=person.id, name=person.name, title=person.title, org=person.org_name
                )
            )
    known = {
        p.id
        for p, _ in people
        if p.stage == "replied"
        or (p.id in extra.meetings and extra.meetings[p.id].status == "done")
    }
    return Connections(
        groups=[
            ConnectionGroup(kind=kind, label=LABELS[kind], people=found)
            for kind, found in groups.items()
            if found
        ],
        paths=_paths(people, known),
        none=alone,
    )
