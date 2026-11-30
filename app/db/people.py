"""No RLS backstop on this database, so every query here filters by user_id
explicitly. That filter is the authorization boundary, not a convenience."""

from __future__ import annotations

import hashlib
from typing import Any
from uuid import UUID

from sqlalchemy import and_, case, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.company import Company
from app.models.person import Person as PersonModel
from app.schemas.dossier import Person


def _dedup_key(company_id: UUID, name: str) -> str:
    """What a re-research upserts onto: the same person found again updates
    this row instead of duplicating it."""
    return hashlib.sha1(f"{company_id}:{name.strip().lower()}".encode()).hexdigest()[:16]


async def upsert_people(
    db: AsyncSession, *, user_id: UUID, company_id: UUID, people: list[Person]
) -> list[PersonModel]:
    """Upserts on (company_id, dedup_key). stage and contacted_at are
    deliberately excluded from the update set - re-research must not reset
    a person's pipeline progress, same rule _company_fields_from_dossier
    already follows for companies. A field the new run did not find (email,
    linkedin_url, title) keeps its stored value, so an enriched email
    survives a re-research that ran without the user's provider.

    Does not commit: the caller pairs this with the company upsert and the
    research_runs insert, and commits all three together.
    """
    if not people:
        return []

    rows = [
        {
            "user_id": user_id,
            "company_id": company_id,
            "name": person.name,
            "role_category": person.role_category.value,
            "title": person.title,
            "email": person.email,
            "linkedin_url": person.linkedin_url,
            "source": person.source,
            "dedup_key": _dedup_key(company_id, person.name),
        }
        for person in people
    ]

    insert_stmt = insert(PersonModel).values(rows)
    statement = insert_stmt.on_conflict_do_update(
        index_elements=[PersonModel.company_id, PersonModel.dedup_key],
        set_={
            "name": insert_stmt.excluded.name,
            "role_category": insert_stmt.excluded.role_category,
            "title": func.coalesce(insert_stmt.excluded.title, PersonModel.title),
            "email": func.coalesce(insert_stmt.excluded.email, PersonModel.email),
            "linkedin_url": func.coalesce(
                insert_stmt.excluded.linkedin_url, PersonModel.linkedin_url
            ),
            # The source describes where the stored email came from, so it
            # stays with that email when the new run found none.
            "source": case(
                (
                    and_(insert_stmt.excluded.email.is_(None), PersonModel.email.is_not(None)),
                    PersonModel.source,
                ),
                else_=insert_stmt.excluded.source,
            ),
            "updated_at": func.now(),
        },
    ).returning(PersonModel)
    # Without populate_existing, RETURNING hands back the identity map's
    # pre-update instance and the change appears to no-op.
    result = await db.execute(statement, execution_options={"populate_existing": True})
    return list(result.scalars().all())


async def list_people_for_company(
    db: AsyncSession, *, user_id: UUID, company_id: UUID
) -> list[PersonModel]:
    result = await db.execute(
        select(PersonModel)
        .where(PersonModel.user_id == user_id, PersonModel.company_id == company_id)
        .order_by(PersonModel.created_at.asc())
    )
    return list(result.scalars().all())


async def list_people(
    db: AsyncSession, *, user_id: UUID, stage: str | None, page: int, page_size: int
) -> tuple[list[tuple[PersonModel, str]], int]:
    """(person, company_domain) pairs, newest-updated first, across every
    company the caller owns - what the contacts board's columns page
    through. The join is inner, not outer: a person row never outlives its
    company (ondelete='CASCADE'), so every row has one."""
    filters = [PersonModel.user_id == user_id]
    if stage:
        filters.append(PersonModel.stage == stage)

    total = await db.scalar(select(func.count()).select_from(PersonModel).where(*filters))

    result = await db.execute(
        select(PersonModel, Company.domain)
        .join(Company, Company.id == PersonModel.company_id)
        .where(*filters)
        .order_by(PersonModel.updated_at.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    return [(row[0], row[1]) for row in result.all()], total or 0


async def get_person(
    db: AsyncSession, *, user_id: UUID, person_id: UUID, for_update: bool = False
) -> PersonModel | None:
    """None whether the row is missing or just someone else's: a guessed id
    must not confirm another user's data exists."""
    statement = select(PersonModel).where(
        PersonModel.id == person_id, PersonModel.user_id == user_id
    )
    if for_update:
        statement = statement.with_for_update()
    result = await db.execute(statement)
    return result.scalar_one_or_none()


async def update_person(
    db: AsyncSession, *, user_id: UUID, person_id: UUID, values: dict[str, Any]
) -> PersonModel | None:
    """None rather than raising when the row isn't the caller's, so callers
    can phrase their own 404. user_id is in the WHERE clause, not just
    checked beforehand, so the write itself can't cross accounts."""
    statement = (
        update(PersonModel)
        .where(PersonModel.id == person_id, PersonModel.user_id == user_id)
        .values(**values, updated_at=func.now())
        .returning(PersonModel)
    )
    result = await db.execute(statement, execution_options={"populate_existing": True})
    person = result.scalar_one_or_none()
    await db.commit()
    return person


async def set_contact_picks(
    db: AsyncSession,
    *,
    user_id: UUID,
    company_id: UUID,
    picks: list[tuple[UUID, str]],
    fallback: bool = False,
) -> None:
    """Replaces the company's picks: ranked 1.. in the order given, everyone
    else cleared. Does not commit, like upsert_people."""
    await db.execute(
        update(PersonModel)
        .where(PersonModel.user_id == user_id, PersonModel.company_id == company_id)
        .values(contact_rank=None, contact_reason=None, contact_fallback=False)
    )
    for rank, (person_id, reason) in enumerate(picks, start=1):
        await db.execute(
            update(PersonModel)
            .where(
                PersonModel.id == person_id,
                PersonModel.user_id == user_id,
                PersonModel.company_id == company_id,
            )
            .values(contact_rank=rank, contact_reason=reason, contact_fallback=fallback)
        )


async def first_picks(
    db: AsyncSession, *, user_id: UUID, company_ids: list[UUID]
) -> dict[UUID, PersonModel]:
    """Each company's first person to contact (contact_rank 1), if any."""
    if not company_ids:
        return {}
    result = await db.execute(
        select(PersonModel).where(
            PersonModel.user_id == user_id,
            PersonModel.company_id.in_(company_ids),
            PersonModel.contact_rank == 1,
        )
    )
    return {person.company_id: person for person in result.scalars().all()}
