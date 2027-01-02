"""No RLS backstop on this database, so every query here filters by user_id
explicitly. That filter is the authorization boundary, not a convenience."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import and_, case, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.paging import total_from_page
from app.models.company import Company
from app.models.person import Person as PersonModel
from app.schemas.dossier import EmailStatus, Person
from app.services.email_trust import TRUST_ORDER, default_status, trust_rank


def _dedup_key(company_id: UUID, name: str) -> str:
    """What a re-research upserts onto: the same person found again updates
    this row instead of duplicating it."""
    return hashlib.sha1(f"{company_id}:{name.strip().lower()}".encode()).hexdigest()[:16]


def _trust_rank_sql(column: Any) -> Any:
    ranks = {status.value: trust_rank(status) for status in TRUST_ORDER}
    return case(ranks, value=column, else_=trust_rank(None))


def _row_for(
    company_id: UUID, user_id: UUID, goal_id: UUID, person: Person, now: datetime
) -> dict[str, Any]:
    status = (
        (person.email_status or default_status(person.email, person.source))
        if person.email
        else None
    )
    return {
        "user_id": user_id,
        "goal_id": goal_id,
        "company_id": company_id,
        "name": person.name,
        "role_category": person.role_category.value,
        "title": person.title,
        "email": person.email,
        "linkedin_url": person.linkedin_url,
        "source": person.source,
        "email_status": status.value if status else None,
        "email_confidence": person.email_confidence if person.email else None,
        "email_provider": person.email_provider if person.email else None,
        "email_checked_at": person.email_checked_at if person.email else None,
        "source_url": person.source_url,
        "first_found_at": now,
        "last_seen_at": person.last_seen_at or now,
        "dedup_key": _dedup_key(company_id, person.name),
    }


async def upsert_people(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, company_id: UUID, people: list[Person]
) -> list[PersonModel]:
    """Upserts on (company_id, dedup_key). stage, contacted_at and the
    outcome fields are deliberately excluded from the update set -
    re-research must not reset a person's pipeline progress or what the user
    learned, same rule _company_fields_from_dossier already follows for
    companies. A field the new run did not find (linkedin_url, title) keeps
    its stored value.

    The stored email is replaced only by a non-null one at least as
    trustworthy (services/email_trust.py), so an enriched email survives a
    re-research that ran without the user's provider and a weaker run never
    downgrades it. Its status, confidence, provider and check time, and the
    source, move with it. A bounced address is never put back.

    Does not commit: the caller pairs this with the company upsert and the
    research_runs insert, and commits all three together.
    """
    if not people:
        return []

    now = datetime.now(UTC)
    rows = [_row_for(company_id, user_id, goal_id, person, now) for person in people]

    insert_stmt = insert(PersonModel).values(rows)
    new = insert_stmt.excluded
    take_new = and_(
        new.email.is_not(None),
        or_(
            PersonModel.email.is_(None),
            and_(
                _trust_rank_sql(new.email_status) >= _trust_rank_sql(PersonModel.email_status),
                or_(
                    new.email != PersonModel.email,
                    PersonModel.email_status.is_distinct_from(EmailStatus.bounced.value),
                ),
            ),
        ),
    )

    def with_email(column: Any, incoming: Any) -> Any:
        return case((take_new, incoming), else_=column)

    statement = insert_stmt.on_conflict_do_update(
        index_elements=[PersonModel.company_id, PersonModel.dedup_key],
        set_={
            "name": new.name,
            "role_category": new.role_category,
            "title": func.coalesce(new.title, PersonModel.title),
            "email": with_email(PersonModel.email, new.email),
            "email_status": with_email(PersonModel.email_status, new.email_status),
            "email_confidence": with_email(PersonModel.email_confidence, new.email_confidence),
            "email_provider": with_email(PersonModel.email_provider, new.email_provider),
            "email_checked_at": with_email(PersonModel.email_checked_at, new.email_checked_at),
            "linkedin_url": func.coalesce(new.linkedin_url, PersonModel.linkedin_url),
            # The source describes where the stored email came from, so it
            # stays with that email when the new one is not taken.
            "source": case(
                (and_(PersonModel.email.is_not(None), ~take_new), PersonModel.source),
                else_=new.source,
            ),
            "source_url": func.coalesce(new.source_url, PersonModel.source_url),
            "first_found_at": func.coalesce(PersonModel.first_found_at, new.first_found_at),
            "last_seen_at": new.last_seen_at,
            "updated_at": func.now(),
        },
    ).returning(PersonModel)
    # Without populate_existing, RETURNING hands back the identity map's
    # pre-update instance and the change appears to no-op.
    result = await db.execute(statement, execution_options={"populate_existing": True})
    return list(result.scalars().all())


async def list_people_for_company(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, company_id: UUID
) -> list[PersonModel]:
    result = await db.execute(
        select(PersonModel)
        .where(
            PersonModel.user_id == user_id,
            PersonModel.goal_id == goal_id,
            PersonModel.company_id == company_id,
        )
        .order_by(PersonModel.created_at.asc())
    )
    return list(result.scalars().all())


async def list_people(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, stage: str | None, page: int, page_size: int
) -> tuple[list[tuple[PersonModel, str]], int]:
    """(person, company_domain) pairs, newest-updated first, across every
    company the caller owns - what the contacts board's columns page
    through. Only people with a company: a meet people person has none and
    is read through that journey's own routes."""
    filters = [
        PersonModel.user_id == user_id,
        PersonModel.goal_id == goal_id,
        PersonModel.company_id.is_not(None),
    ]
    if stage:
        filters.append(PersonModel.stage == stage)

    offset = (page - 1) * page_size
    result = await db.execute(
        select(PersonModel, Company.domain)
        .join(Company, Company.id == PersonModel.company_id)
        .where(*filters)
        .order_by(PersonModel.updated_at.desc())
        .offset(offset)
        .limit(page_size)
    )
    rows = [(row[0], row[1]) for row in result.all()]
    total = total_from_page(rows, offset=offset, limit=page_size)
    if total is None:
        total = await db.scalar(select(func.count()).select_from(PersonModel).where(*filters))
    return rows, total or 0


async def search_people(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, search: str | None, limit: int
) -> tuple[list[tuple[PersonModel, str | None]], int]:
    """(person, company domain) for everyone on the goal, those with no company included."""
    filters = [PersonModel.user_id == user_id, PersonModel.goal_id == goal_id]
    if search:
        filters.append(
            or_(
                *(
                    column.icontains(search, autoescape=True)
                    for column in (PersonModel.name, PersonModel.org_name, Company.domain)
                )
            )
        )
    result = await db.execute(
        select(PersonModel, Company.domain, func.count().over())
        .outerjoin(Company, Company.id == PersonModel.company_id)
        .where(*filters)
        .order_by(PersonModel.updated_at.desc())
        .limit(limit)
    )
    rows = result.all()
    return [(person, domain) for person, domain, _ in rows], rows[0][2] if rows else 0


async def count_by_stage(db: AsyncSession, *, user_id: UUID, goal_id: UUID) -> dict[str, int]:
    rows = await db.execute(
        select(PersonModel.stage, func.count())
        .where(PersonModel.user_id == user_id, PersonModel.goal_id == goal_id)
        .group_by(PersonModel.stage)
    )
    return {str(stage): count for stage, count in rows}


async def get_person(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, person_id: UUID, for_update: bool = False
) -> PersonModel | None:
    """None whether the row is missing or just someone else's: a guessed id
    must not confirm another user's data exists."""
    statement = select(PersonModel).where(
        PersonModel.id == person_id, PersonModel.user_id == user_id, PersonModel.goal_id == goal_id
    )
    if for_update:
        statement = statement.with_for_update()
    result = await db.execute(statement)
    return result.scalar_one_or_none()


async def update_person(
    db: AsyncSession,
    *,
    user_id: UUID,
    goal_id: UUID,
    person_id: UUID,
    values: dict[str, Any],
    commit: bool = True,
) -> PersonModel | None:
    """None rather than raising when the row isn't the caller's, so callers
    can phrase their own 404. user_id is in the WHERE clause, not just
    checked beforehand, so the write itself can't cross accounts."""
    statement = (
        update(PersonModel)
        .where(
            PersonModel.id == person_id,
            PersonModel.user_id == user_id,
            PersonModel.goal_id == goal_id,
        )
        .values(**values, updated_at=func.now())
        .returning(PersonModel)
    )
    result = await db.execute(statement, execution_options={"populate_existing": True})
    person = result.scalar_one_or_none()
    if commit:
        await db.commit()
    return person


async def set_contact_picks(
    db: AsyncSession,
    *,
    user_id: UUID,
    goal_id: UUID,
    company_id: UUID,
    picks: list[tuple[UUID, str]],
    fallback: bool = False,
) -> None:
    """Replaces the company's picks: ranked 1.. in the order given, everyone
    else cleared. Does not commit, like upsert_people."""
    await db.execute(
        update(PersonModel)
        .where(
            PersonModel.user_id == user_id,
            PersonModel.goal_id == goal_id,
            PersonModel.company_id == company_id,
        )
        .values(contact_rank=None, contact_reason=None, contact_fallback=False)
    )
    for rank, (person_id, reason) in enumerate(picks, start=1):
        await db.execute(
            update(PersonModel)
            .where(
                PersonModel.id == person_id,
                PersonModel.user_id == user_id,
                PersonModel.goal_id == goal_id,
                PersonModel.company_id == company_id,
            )
            .values(contact_rank=rank, contact_reason=reason, contact_fallback=fallback)
        )


async def wrong_person_names(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, company_id: UUID
) -> frozenset[str]:
    """Names the user marked as the wrong person here: never picked again."""
    result = await db.execute(
        select(PersonModel.name).where(
            PersonModel.user_id == user_id,
            PersonModel.goal_id == goal_id,
            PersonModel.company_id == company_id,
            PersonModel.outcome == "wrong_person",
        )
    )
    return frozenset(result.scalars().all())


async def first_picks(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, company_ids: list[UUID]
) -> dict[UUID, PersonModel]:
    """Each company's first person to contact (contact_rank 1), if any."""
    if not company_ids:
        return {}
    result = await db.execute(
        select(PersonModel).where(
            PersonModel.user_id == user_id,
            PersonModel.goal_id == goal_id,
            PersonModel.company_id.in_(company_ids),
            PersonModel.contact_rank == 1,
        )
    )
    return {person.company_id: person for person in result.scalars().all()}
