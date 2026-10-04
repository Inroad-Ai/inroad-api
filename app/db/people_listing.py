"""No RLS backstop on this database, so every query here filters by user_id
explicitly. That filter is the authorization boundary, not a convenience."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import ColumnElement, and_, func, not_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.search import LIKE_ESCAPE, like_pattern
from app.models.company import Company
from app.models.person import Person as PersonModel
from app.schemas.people import PersonFilters, PersonSort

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
    """The search clause reads Company.domain, so callers must join Company."""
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
    """(person, company_domain) pairs across every company the caller owns. The join
    is inner, not outer: a person row never outlives its company (ondelete='CASCADE')."""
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
        .order_by(_SORT_TO_ORDER[sort], PersonModel.id)  # id breaks ties so paging is stable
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
    """A page of companies with only their matching people; companies with none are
    left out. Company.user_id is checked again as a second guard on the people query."""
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
    """Only the shared filters apply, never role or stage, so one chip does not zero the rest."""
    result = await db.execute(
        select(PersonModel.role_category, PersonModel.stage, func.count())
        .select_from(PersonModel)
        .join(Company, Company.id == PersonModel.company_id)
        .where(*_scope_clauses(user_id, filters))
        .group_by(PersonModel.role_category, PersonModel.stage)
    )
    return [(row[0], row[1], row[2]) for row in result.all()]
