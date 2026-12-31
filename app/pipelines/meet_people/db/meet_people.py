"""Meet people persistence. No RLS backstop on this database, so every query
here filters by user_id explicitly: that filter is the authorization boundary."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import and_, case, delete, exists, func, or_, select, true
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.goal import Goal
from app.models.outreach_draft import OutreachDraft
from app.models.person import Person
from app.pipelines.meet_people.models.meet_people import (
    MeetPeoplePreferences,
    MeetPeopleResult,
    PersonSource,
)
from app.pipelines.meet_people.schemas.meet import Candidate
from app.pipelines.meet_people.services.gates import Known
from app.pipelines.meet_people.services.ranking import left_out

SOURCE = "meet_people"
# Extra rows read so that left out titles do not empty the list.
_LEFT_OUT_ROOM = 100
STARTING_STAGE = "found"
# A person the user turned down: marked wrong, or closed.
_DISMISSED = or_(Person.outcome == "wrong_person", Person.stage == "closed")
# A person the user acts on: past the starting stage, or with an outcome.
_ACTING = or_(Person.stage != STARTING_STAGE, Person.outcome.is_not(None))


def dedup_key(goal_id: UUID, name: str, org: str | None) -> str:
    raw = f"{goal_id}:{name.strip().lower()}:{(org or '').strip().lower()}"
    return hashlib.sha1(raw.encode()).hexdigest()[:16]


async def goal_known(db: AsyncSession, *, user_id: UUID, goal_id: UUID) -> list[Known]:
    """Every person already in this goal, turned down first, then contacted,
    then the rest."""
    status = case((_DISMISSED, "dismissed"), (_ACTING, "contacted"), else_="saved")
    order = case((_DISMISSED, 0), (_ACTING, 1), else_=2)
    rows = await db.execute(
        select(Person.name, status, Person.org_name, Person.org_domain)
        .where(Person.user_id == user_id, Person.goal_id == goal_id)
        .order_by(order, Person.created_at)
    )
    return [Known(name=r[0], status=str(r[1]), org=r[2], domain=r[3]) for r in rows.all()]


async def goal_people_names(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID
) -> list[tuple[str, str]]:
    """(name, status) in goal_known's order."""
    return [(k.name, k.status) for k in await goal_known(db, user_id=user_id, goal_id=goal_id)]


def _row(
    user_id: UUID, goal_id: UUID, run_id: UUID | None, person: Candidate, now: datetime
) -> dict:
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
        "fit_breakdown": [c.model_dump() for c in person.fit_breakdown] or None,
        "common_ground": [c.model_dump() for c in person.common_ground] or None,
        "open_to_talk": person.open_to_talk.model_dump() if person.open_to_talk else None,
        "rank_score": person.rank,
        "email": person.email,
        "email_status": person.email_status if person.email else None,
        "email_provider": person.email_provider if person.email else None,
        "email_checked_at": person.email_checked_at,
        "source": SOURCE,
        "source_url": first.url if first else None,
        "first_found_at": now,
        "last_seen_at": now,
        "dedup_key": dedup_key(goal_id, person.name, person.org_domain or person.org),
    }


def _by_key(goal_id: UUID, people: list[Candidate]) -> dict[str, Candidate]:
    """One person per key: two with one key would make the upsert touch a row twice."""
    by_key: dict[str, Candidate] = {}
    for person in people:
        key = dedup_key(goal_id, person.name, person.org_domain or person.org)
        if key in by_key:
            urls = {s.url for s in by_key[key].sources}
            by_key[key].sources += [s for s in person.sources if s.url not in urls]
        else:
            by_key[key] = person.model_copy(deep=True)
    return by_key


async def _upsert_people(
    db: AsyncSession,
    *,
    user_id: UUID,
    goal_id: UUID,
    run_id: UUID,
    by_key: dict[str, Candidate],
    preview: bool,
) -> None:
    """A person found again keeps their stage, outcome and stored email. A
    preview only rewrites this run's own rows: a person an earlier search
    found keeps theirs until the final save."""
    if not by_key:
        return
    now = datetime.now(UTC)
    people = list(by_key.values())
    statement = insert(Person).values([_row(user_id, goal_id, run_id, p, now) for p in people])
    new = statement.excluded
    keep_email = and_(Person.email.is_not(None), Person.user_id == user_id)
    owner = Person.user_id == user_id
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
            "fit_breakdown": new.fit_breakdown,
            "common_ground": new.common_ground,
            "open_to_talk": func.coalesce(new.open_to_talk, Person.open_to_talk),
            "rank_score": new.rank_score,
            "email": case((keep_email, Person.email), else_=new.email),
            "email_status": case((keep_email, Person.email_status), else_=new.email_status),
            "email_provider": case((keep_email, Person.email_provider), else_=new.email_provider),
            "email_checked_at": func.coalesce(new.email_checked_at, Person.email_checked_at),
            "source_url": func.coalesce(new.source_url, Person.source_url),
            "last_seen_at": new.last_seen_at,
            "updated_at": func.now(),
        },
        where=and_(owner, Person.run_id == run_id) if preview else owner,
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
        for key, person in by_key.items()
        if key in ids
        for source in person.sources
    ]
    if sources:
        await db.execute(
            insert(PersonSource)
            .values(sources)
            .on_conflict_do_nothing(index_elements=["person_id", "url"])
        )


async def save_preview(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, run_id: UUID, people: list[Candidate]
) -> None:
    """The people kept so far, before scoring, so the user sees them while
    the run goes on. fit_score stays null until the final save."""
    by_key = _by_key(goal_id, people)
    for person in by_key.values():
        person.fit, person.why, person.fit_breakdown = None, None, []
    await _upsert_people(
        db, user_id=user_id, goal_id=goal_id, run_id=run_id, by_key=by_key, preview=True
    )
    await db.commit()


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
    just_missed: list[dict[str, Any]] | None = None,
) -> None:
    """People, their sources and the run's result, in one transaction. This
    run's previews that did not make it are deleted, unless the user already
    acts on them; a retried run writes the same rows once."""
    by_key = _by_key(goal_id, people)
    await _upsert_people(
        db, user_id=user_id, goal_id=goal_id, run_id=run_id, by_key=by_key, preview=False
    )
    await db.execute(
        delete(Person).where(
            Person.user_id == user_id,
            Person.goal_id == goal_id,
            Person.run_id == run_id,
            Person.company_id.is_(None),
            Person.source == SOURCE,
            Person.fit_score.is_(None),
            Person.stage == STARTING_STAGE,
            Person.outcome.is_(None),
            # Someone already written to stays.
            ~exists().where(OutreachDraft.person_id == Person.id, OutreachDraft.user_id == user_id),
            Person.dedup_key.not_in(list(by_key)) if by_key else true(),
        )
    )
    result = insert(MeetPeopleResult).values(
        user_id=user_id,
        goal_id=goal_id,
        run_id=run_id,
        plan=plan,
        counts=counts,
        notes=notes,
        just_missed=just_missed or [],
    )
    await db.execute(
        result.on_conflict_do_update(
            index_elements=[MeetPeopleResult.run_id],
            set_={"plan": result.excluded.plan, "counts": result.excluded.counts,
                  "notes": result.excluded.notes, "just_missed": result.excluded.just_missed},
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


async def _people_with_sources(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, run_id: UUID | None
) -> list[tuple[Person, list[PersonSource]]]:
    """Best fit first, each with their sources. run_id None: the whole goal."""
    query = select(Person).where(
        Person.user_id == user_id, Person.goal_id == goal_id, Person.company_id.is_(None)
    )
    if run_id is not None:
        query = query.where(Person.run_id == run_id)
    people = list(
        (
            await db.execute(query.order_by(Person.fit_score.desc().nulls_last(), Person.name))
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


async def save_found(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, people: list[Candidate]
) -> int:
    """People a research session found, each with the quote that names them.
    One already in the goal is left exactly as it is. Returns how many were new."""
    by_key = _by_key(goal_id, people)
    if not by_key:
        return 0
    now = datetime.now(UTC)
    rows = []
    for person in by_key.values():
        row = _row(user_id, goal_id, None, person, now)
        rows.append({**row, "source": "agents", "found_by": ["agents"]})
    ids = {
        row.dedup_key: row.id
        for row in (
            await db.execute(
                insert(Person)
                .values(rows)
                .on_conflict_do_nothing(
                    index_elements=[Person.goal_id, Person.dedup_key],
                    index_where=Person.company_id.is_(None),
                )
                .returning(Person.id, Person.dedup_key)
            )
        ).all()
    }
    sources = [
        {
            "user_id": user_id,
            "person_id": ids[key],
            "kind": source.kind,
            "url": source.url,
            "quote": source.quote,
            "seen_at": source.seen_at,
        }
        for key, person in by_key.items()
        if key in ids
        for source in person.sources
    ]
    if sources:
        await db.execute(insert(PersonSource).values(sources))
    return len(ids)


async def latest_result(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID
) -> MeetPeopleResult | None:
    """The newest finished search of the goal."""
    return await db.scalar(
        select(MeetPeopleResult)
        .where(MeetPeopleResult.user_id == user_id, MeetPeopleResult.goal_id == goal_id)
        .order_by(MeetPeopleResult.created_at.desc())
        .limit(1)
        .execution_options(populate_existing=True)
    )


async def saved_as(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, person: Candidate
) -> Person | None:
    """The row a search would have saved this person in."""
    return await db.scalar(
        select(Person).where(
            Person.user_id == user_id,
            Person.goal_id == goal_id,
            Person.company_id.is_(None),
            Person.dedup_key == dedup_key(goal_id, person.name, person.org_domain or person.org),
        )
    )


async def add_person(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, run_id: UUID, person: Candidate
) -> None:
    """One person added to a finished search, with their sources."""
    await _upsert_people(
        db,
        user_id=user_id,
        goal_id=goal_id,
        run_id=run_id,
        by_key=_by_key(goal_id, [person]),
        preview=False,
    )
    await db.commit()


async def meet_persons(db: AsyncSession, *, user_id: UUID) -> list[Person]:
    """Everyone saved by the user's meet people goals."""
    rows = await db.scalars(
        select(Person)
        .join(Goal, Goal.id == Person.goal_id)
        .where(Person.user_id == user_id, Goal.user_id == user_id, Goal.journey == "meet_people")
    )
    return list(rows)


async def run_people(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, run_id: UUID
) -> list[tuple[Person, list[PersonSource]]]:
    """The people a run found, best fit first, each with their sources."""
    return await _people_with_sources(db, user_id=user_id, goal_id=goal_id, run_id=run_id)


async def goal_people(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID
) -> list[tuple[Person, list[PersonSource]]]:
    """Every person this goal's searches found, best fit first."""
    return await _people_with_sources(db, user_id=user_id, goal_id=goal_id, run_id=None)


async def people_by_name(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, names: set[str]
) -> dict[str, list[tuple[UUID, bool, str | None]]]:
    """(id, has an email that works, organization) of the goal's people with these names, by
    name in small letters. Anyone the user turned down is left out."""
    can_write = and_(
        Person.email.is_not(None),
        Person.email_status.is_distinct_from("bounced"),
        Person.outcome.is_distinct_from("bounced"),
    )
    rows = await db.execute(
        select(Person.name, Person.id, can_write, Person.org_name).where(
            Person.user_id == user_id,
            Person.goal_id == goal_id,
            func.lower(func.regexp_replace(func.btrim(Person.name), r"\s+", " ", "g")).in_(names),
            Person.outcome.is_distinct_from("wrong_person"),
            Person.stage != "closed",
        )
    )
    held: dict[str, list[tuple[UUID, bool, str | None]]] = {}
    for name, person_id, has_email, org in rows.all():
        held.setdefault(" ".join(name.lower().split()), []).append((person_id, has_email, org))
    return held


async def draft_candidates(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, limit: int
) -> list[UUID]:
    """Scored people with an email and nothing written to them yet, best fit first."""
    written = select(OutreachDraft.person_id).where(
        OutreachDraft.user_id == user_id, OutreachDraft.goal_id == goal_id
    )
    titles = await db.scalar(
        select(MeetPeoplePreferences.leave_out_titles).where(
            MeetPeoplePreferences.user_id == user_id, MeetPeoplePreferences.goal_id == goal_id
        )
    )
    rows = await db.execute(
        select(Person.id, Person.title)
        .where(
            Person.user_id == user_id,
            Person.goal_id == goal_id,
            Person.stage == STARTING_STAGE,
            Person.outcome.is_(None),
            Person.not_now_since.is_(None),
            Person.email.is_not(None),
            Person.email_status.is_distinct_from("bounced"),
            Person.fit_score.is_not(None),
            Person.id.not_in(written),
        )
        .order_by(Person.rank_score.desc().nulls_last(), Person.fit_score.desc(), Person.name)
        .limit(limit + _LEFT_OUT_ROOM)
    )
    return [r.id for r in rows.all() if not left_out(r.title, titles or [])][:limit]
