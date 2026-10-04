"""No RLS backstop on this database, so every query here filters by user_id
explicitly. That filter is the authorization boundary, not a convenience."""

from __future__ import annotations

import hashlib
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import ColumnElement, and_, func, not_, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.search import LIKE_ESCAPE, like_pattern
from app.models.company import Company
from app.models.person import Person as PersonModel
from app.schemas.dossier import Person
from app.schemas.people import PersonFilters, PersonSort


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
    already follows for companies.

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
            "title": insert_stmt.excluded.title,
            "email": insert_stmt.excluded.email,
            "linkedin_url": insert_stmt.excluded.linkedin_url,
            "source": insert_stmt.excluded.source,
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


_SORT_TO_ORDER = {
    PersonSort.updated_desc: PersonModel.updated_at.desc(),
    PersonSort.updated_asc: PersonModel.updated_at.asc(),
    PersonSort.name_asc: func.lower(PersonModel.name).asc(),
    PersonSort.name_desc: func.lower(PersonModel.name).desc(),
    PersonSort.contacted_asc: PersonModel.contacted_at.asc().nulls_last(),
}

# An email of "" or whitespace is as good as none for reaching someone.
_HAS_EMAIL = and_(PersonModel.email.is_not(None), func.btrim(PersonModel.email) != "")


def _scope_clauses(user_id: UUID, filters: PersonFilters) -> list[ColumnElement[bool]]:
    """The caller's rows plus the shared narrowing. The search clause reads
    Company.domain, so any query using it has to join Company."""
    clauses: list[ColumnElement[bool]] = [PersonModel.user_id == user_id]
    if filters.search:
        pattern = like_pattern(filters.search)
        clauses.append(
            or_(
                PersonModel.name.ilike(pattern, escape=LIKE_ESCAPE),
                PersonModel.title.ilike(pattern, escape=LIKE_ESCAPE),
                Company.domain.ilike(pattern, escape=LIKE_ESCAPE),
            )
        )
    if filters.company_id:
        clauses.append(PersonModel.company_id == filters.company_id)
    if filters.has_email is not None:
        clauses.append(_HAS_EMAIL if filters.has_email else not_(_HAS_EMAIL))
    return clauses


async def list_people(
    db: AsyncSession,
    *,
    user_id: UUID,
    filters: PersonFilters,
    stage: str | None,
    role: str | None,
    contacted_before: datetime | None,
    sort: PersonSort,
    page: int,
    page_size: int,
) -> tuple[list[tuple[PersonModel, str]], int]:
    """(person, company_domain) pairs across every company the caller owns -
    what the contacts board's columns page through. The join is inner, not
    outer: a person row never outlives its company (ondelete='CASCADE'), so
    every row has one. The id tiebreaker keeps paging stable when the sort
    column has ties."""
    clauses = _scope_clauses(user_id, filters)
    if stage:
        clauses.append(PersonModel.stage == stage)
    if role:
        clauses.append(PersonModel.role_category == role)
    if contacted_before:
        clauses.append(PersonModel.contacted_at < contacted_before)

    total = await db.scalar(
        select(func.count())
        .select_from(PersonModel)
        .join(Company, Company.id == PersonModel.company_id)
        .where(*clauses)
    )

    result = await db.execute(
        select(PersonModel, Company.domain)
        .join(Company, Company.id == PersonModel.company_id)
        .where(*clauses)
        .order_by(_SORT_TO_ORDER[sort], PersonModel.id)
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    return [(row[0], row[1]) for row in result.all()], total or 0


async def list_people_grouped_by_company(
    db: AsyncSession,
    *,
    user_id: UUID,
    filters: PersonFilters,
    role: str | None,
    page: int,
    page_size: int,
) -> tuple[list[tuple[Company, list[PersonModel]]], int]:
    """A page of companies, ordered by domain, each with the people at it
    that match the filters. A company with no matching person is left out,
    and inside a company only the matching people appear. The total counts
    companies. The company page comes from the user-scoped people query, and
    Company.user_id is checked again, so neither step can cross accounts."""
    clauses = _scope_clauses(user_id, filters)
    if role:
        clauses.append(PersonModel.role_category == role)

    matching_company_ids = (
        select(PersonModel.company_id)
        .join(Company, Company.id == PersonModel.company_id)
        .where(*clauses)
        .distinct()
    )
    total = await db.scalar(select(func.count()).select_from(matching_company_ids.subquery()))

    companies = list(
        (
            await db.execute(
                select(Company)
                .where(Company.user_id == user_id, Company.id.in_(matching_company_ids))
                .order_by(Company.domain.asc(), Company.id)
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
        )
        .scalars()
        .all()
    )
    if not companies:
        return [], total or 0

    people = (
        (
            await db.execute(
                select(PersonModel)
                .join(Company, Company.id == PersonModel.company_id)
                .where(*clauses, PersonModel.company_id.in_([company.id for company in companies]))
                .order_by(func.lower(PersonModel.name), PersonModel.id)
            )
        )
        .scalars()
        .all()
    )
    by_company: dict[UUID, list[PersonModel]] = {company.id: [] for company in companies}
    for person in people:
        by_company[person.company_id].append(person)
    return [(company, by_company[company.id]) for company in companies], total or 0


async def count_people_by_role_and_stage(
    db: AsyncSession, *, user_id: UUID, filters: PersonFilters
) -> list[tuple[str, str, int]]:
    """(role, stage, count) for the rows the shared filters leave in. Only
    the shared filters apply, never a role or stage choice, so picking one
    chip does not zero out the others."""
    result = await db.execute(
        select(PersonModel.role_category, PersonModel.stage, func.count())
        .select_from(PersonModel)
        .join(Company, Company.id == PersonModel.company_id)
        .where(*_scope_clauses(user_id, filters))
        .group_by(PersonModel.role_category, PersonModel.stage)
    )
    return [(row[0], row[1], row[2]) for row in result.all()]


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
