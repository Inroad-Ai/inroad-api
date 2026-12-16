"""Meet people persistence. No RLS backstop on this database, so every query
here filters by user_id explicitly: that filter is the authorization boundary."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.person import Person
from app.pipelines.meet_people.models.meet_people import MeetPeopleResult, PersonSource
from app.pipelines.meet_people.schemas.meet import Candidate

SOURCE = "meet_people"
# A person the user turned down: marked wrong, or closed.
_DISMISSED = or_(Person.outcome == "wrong_person", Person.stage == "closed")


def dedup_key(goal_id: UUID, name: str, org: str | None) -> str:
    raw = f"{goal_id}:{name.strip().lower()}:{(org or '').strip().lower()}"
    return hashlib.sha1(raw.encode()).hexdigest()[:16]


async def goal_people_names(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID
) -> list[tuple[str, bool]]:
    """(name, dismissed) for every person already in this goal."""
    rows = await db.execute(
        select(Person.name, _DISMISSED).where(Person.user_id == user_id, Person.goal_id == goal_id)
    )
    return [(row[0], bool(row[1])) for row in rows.all()]


def _row(user_id: UUID, goal_id: UUID, run_id: UUID, person: Candidate, now: datetime) -> dict:
    first = person.sources[0] if person.sources else None
    return {
        "user_id": user_id,
        "goal_id": goal_id,
        "company_id": None,
        "run_id": run_id,
        "name": person.name,
        "role_category": "other",
        "title": person.title,
        "org_name": person.org,
        "org_domain": person.org_domain,
        "location": person.place,
        "links": person.links.model_dump(),
        "linkedin_url": person.links.linkedin,
        "found_by": person.found_by,
        "fit_score": person.fit,
        "why": person.why,
        "email": person.email,
        "email_status": person.email_status if person.email else None,
        "email_provider": person.email_provider if person.email else None,
        "email_checked_at": person.email_checked_at if person.email else None,
        "source": SOURCE,
        "source_url": first.url if first else None,
        "first_found_at": now,
        "last_seen_at": now,
        "dedup_key": dedup_key(goal_id, person.name, person.org_domain or person.org),
    }


async def save_run(
    db: AsyncSession,
    *,
    user_id: UUID,
    goal_id: UUID,
    run_id: UUID,
    people: list[Candidate],
    plan: dict[str, Any] | None,
    counts: dict[str, Any],
    notes: list[str],
) -> None:
    """People, their sources and the run's result, in one transaction. A
    person found again keeps their stage, outcome and stored email; a
    retried run writes the same rows once."""
    now = datetime.now(UTC)
    # Two people with one key would make the upsert touch a row twice.
    by_key: dict[str, Candidate] = {}
    for person in people:
        key = dedup_key(goal_id, person.name, person.org_domain or person.org)
        if key in by_key:
            urls = {s.url for s in by_key[key].sources}
            by_key[key].sources += [s for s in person.sources if s.url not in urls]
        else:
            by_key[key] = person
    people = list(by_key.values())
    if people:
        statement = insert(Person).values([_row(user_id, goal_id, run_id, p, now) for p in people])
        new = statement.excluded
        keep_email = and_(Person.email.is_not(None), Person.user_id == user_id)
        statement = statement.on_conflict_do_update(
            index_elements=[Person.goal_id, Person.dedup_key],
            index_where=Person.company_id.is_(None),
            set_={
                "run_id": new.run_id,
                "title": func.coalesce(new.title, Person.title),
                "org_name": func.coalesce(new.org_name, Person.org_name),
                "org_domain": func.coalesce(new.org_domain, Person.org_domain),
                "location": func.coalesce(new.location, Person.location),
                "links": new.links,
                "linkedin_url": func.coalesce(new.linkedin_url, Person.linkedin_url),
                "found_by": new.found_by,
                "fit_score": new.fit_score,
                "why": new.why,
                "email": case((keep_email, Person.email), else_=new.email),
                "email_status": case((keep_email, Person.email_status), else_=new.email_status),
                "email_provider": case(
                    (keep_email, Person.email_provider), else_=new.email_provider
                ),
                "email_checked_at": case(
                    (keep_email, Person.email_checked_at), else_=new.email_checked_at
                ),
                "source_url": func.coalesce(new.source_url, Person.source_url),
                "last_seen_at": new.last_seen_at,
                "updated_at": func.now(),
            },
            where=Person.user_id == user_id,
        ).returning(Person.id, Person.dedup_key)
        ids = {row.dedup_key: row.id for row in (await db.execute(statement)).all()}
        sources = [
            {
                "user_id": user_id,
                "person_id": ids[key],
                "kind": source.kind,
                "url": source.url,
                "quote": source.quote,
                "seen_at": source.seen_at,
            }
            for person in people
            if (key := dedup_key(goal_id, person.name, person.org_domain or person.org)) in ids
            for source in person.sources
        ]
        if sources:
            await db.execute(
                insert(PersonSource)
                .values(sources)
                .on_conflict_do_nothing(index_elements=["person_id", "url"])
            )
    result = insert(MeetPeopleResult).values(
        user_id=user_id, goal_id=goal_id, run_id=run_id, plan=plan, counts=counts, notes=notes
    )
    await db.execute(
        result.on_conflict_do_update(
            index_elements=[MeetPeopleResult.run_id],
            set_={"plan": result.excluded.plan, "counts": result.excluded.counts,
                  "notes": result.excluded.notes},
            where=MeetPeopleResult.user_id == user_id,
        )
    )  # fmt: skip
    await db.commit()


async def get_result(db: AsyncSession, *, user_id: UUID, run_id: UUID) -> MeetPeopleResult | None:
    return await db.scalar(
        select(MeetPeopleResult).where(
            MeetPeopleResult.user_id == user_id, MeetPeopleResult.run_id == run_id
        )
    )


async def run_people(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, run_id: UUID
) -> list[tuple[Person, list[PersonSource]]]:
    """The people a run found, best fit first, each with their sources."""
    people = list(
        (
            await db.execute(
                select(Person)
                .where(
                    Person.user_id == user_id,
                    Person.goal_id == goal_id,
                    Person.run_id == run_id,
                    Person.company_id.is_(None),
                )
                .order_by(Person.fit_score.desc().nulls_last(), Person.name)
            )
        ).scalars()
    )
    if not people:
        return []
    sources = (
        await db.execute(
            select(PersonSource)
            .where(
                PersonSource.user_id == user_id,
                PersonSource.person_id.in_([p.id for p in people]),
            )
            .order_by(PersonSource.created_at)
        )
    ).scalars()
    by_person: dict[UUID, list[PersonSource]] = {}
    for source in sources:
        by_person.setdefault(source.person_id, []).append(source)
    return [(person, by_person.get(person.id, [])) for person in people]
