"""Business logic for persisted people records and their pipeline stage.
Distinct from services/people.py, which is the scraping tool that finds
them during a research run - this is what a user's own actions (stage
changes, picking a primary contact) go through afterward.
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.db import companies as companies_db
from app.db import people as people_db
from app.db import people_listing as people_listing_db
from app.models.company import Company
from app.models.person import Person as PersonModel
from app.schemas.dossier import PersonRole
from app.schemas.people import (
    PersonCompanyGroup,
    PersonCompanyGroupsResponse,
    PersonDetail,
    PersonFilters,
    PersonListItem,
    PersonListResponse,
    PersonOut,
    PersonSort,
    PersonStage,
    PersonSummary,
)
from app.services.connectors.enrichment import find_contact_info

_PERSON_NOT_FOUND = AppError("person_not_found", "Person not found", status_code=404)
_COMPANY_NOT_FOUND = AppError("company_not_found", "Company not found", status_code=404)
_OUTREACH_CLOSED = AppError(
    "outreach_closed", "Outreach is closed for this contact", status_code=409
)


def _should_set_contacted_at(current_contacted_at: datetime | None, new_stage: str) -> bool:
    """Set once and never overwritten, same rule
    services/companies.py::_should_set_contacted_at already applies to
    companies - re-entering 'contacted' later keeps the original timestamp."""
    return new_stage == PersonStage.contacted.value and current_contacted_at is None


async def get_person(
    db: AsyncSession, *, user_id: UUID, person_id: UUID, for_update: bool = False
) -> PersonModel:
    """Return one owned contact, optionally holding its row lock until the
    current transaction completes."""
    person = await people_db.get_person(
        db, user_id=user_id, person_id=person_id, for_update=for_update
    )
    if person is None:
        raise _PERSON_NOT_FOUND
    return person


def ensure_outreach_open(person: PersonModel) -> None:
    """Reject outreach mutations for contacts already marked closed."""
    if person.stage == PersonStage.closed.value:
        raise _OUTREACH_CLOSED


def _as_utc(value: datetime | None) -> datetime | None:
    """A timestamp sent without an offset is taken as UTC, so it can be
    compared with the timestamptz column instead of failing the query."""
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value


async def list_people(
    db: AsyncSession,
    *,
    user_id: UUID,
    stage: PersonStage | None,
    page: int,
    page_size: int,
    filters: PersonFilters | None = None,
    role: PersonRole | None = None,
    contacted_before: datetime | None = None,
    sort: PersonSort = PersonSort.updated_desc,
) -> PersonListResponse:
    rows, total = await people_listing_db.list_people(
        db,
        user_id=user_id,
        filters=filters or PersonFilters(),
        stage=stage.value if stage else None,
        role=role.value if role else None,
        contacted_before=_as_utc(contacted_before),
        sort=sort,
        page=page,
        page_size=page_size,
    )
    items = [
        PersonListItem(**PersonOut.model_validate(person).model_dump(), company_domain=domain)
        for person, domain in rows
    ]
    return PersonListResponse(items=items, page=page, page_size=page_size, total=total)


async def list_people_by_company(
    db: AsyncSession,
    *,
    user_id: UUID,
    filters: PersonFilters,
    role: PersonRole | None,
    page: int,
    page_size: int,
) -> PersonCompanyGroupsResponse:
    groups, total = await people_listing_db.list_people_grouped_by_company(
        db,
        user_id=user_id,
        filters=filters,
        role=role.value if role else None,
        page=page,
        page_size=page_size,
    )
    items = [
        PersonCompanyGroup(
            company_id=company.id,
            company_domain=company.domain,
            homepage_title=company.homepage_title,
            logo_url=company.logo_url,
            people=[PersonOut.model_validate(person) for person in people],
        )
        for company, people in groups
    ]
    return PersonCompanyGroupsResponse(items=items, page=page, page_size=page_size, total=total)


async def summarize_people(
    db: AsyncSession, *, user_id: UUID, filters: PersonFilters
) -> PersonSummary:
    rows = await people_listing_db.count_people_by_role_and_stage(
        db, user_id=user_id, filters=filters
    )
    by_role = {role: 0 for role in PersonRole}
    by_stage = {stage: 0 for stage in PersonStage}
    for role, stage, count in rows:
        by_role[PersonRole(role)] += count
        by_stage[PersonStage(stage)] += count
    return PersonSummary(by_role=by_role, by_stage=by_stage)


async def get_person_detail(db: AsyncSession, *, user_id: UUID, person_id: UUID) -> PersonDetail:
    """The person's own row plus enough about their company to show context
    and link back to it - the contacts board's profile view, same "derived
    onto the detail shape" treatment CompanyDetail gives latest_research."""
    person = await get_person(db, user_id=user_id, person_id=person_id)
    company = await companies_db.get_company(db, user_id=user_id, company_id=person.company_id)
    if company is None:
        raise _PERSON_NOT_FOUND
    return PersonDetail(
        **PersonOut.model_validate(person).model_dump(),
        company_domain=company.domain,
        company_homepage_title=company.homepage_title,
    )


async def update_person_stage(
    db: AsyncSession, *, user_id: UUID, person_id: UUID, new_stage: PersonStage
) -> PersonModel:
    current = await get_person(db, user_id=user_id, person_id=person_id)

    values: dict[str, object] = {"stage": new_stage.value}
    if _should_set_contacted_at(current.contacted_at, new_stage.value):
        values["contacted_at"] = datetime.now(UTC)

    updated = await people_db.update_person(db, user_id=user_id, person_id=person_id, values=values)
    if updated is None:
        raise _PERSON_NOT_FOUND
    return updated


async def enrich_person(db: AsyncSession, *, user_id: UUID, person_id: UUID) -> PersonModel:
    """On-demand, one person at a time - the person profile page's own
    "Find contact info" action, distinct from the automatic pass every
    research run makes over everyone still missing an email right after
    they're found (services/connectors/enrichment.enrich_missing_contacts).
    Tries every connector the caller has connected, in priority order (see
    connectors/enrichment.py). Only ever fills a gap: an existing
    email/linkedin_url is never overwritten, and if nothing connected has
    anything new the person comes back unchanged rather than failing."""
    person = await get_person(db, user_id=user_id, person_id=person_id)
    company = await companies_db.get_company(db, user_id=user_id, company_id=person.company_id)
    if company is None:
        raise _PERSON_NOT_FOUND

    match, provider = await find_contact_info(
        db,
        user_id=user_id,
        name=person.name,
        organization_name=company.homepage_title,
        domain=company.domain,
    )

    values: dict[str, object] = {}
    if match is not None:
        if match.email and not person.email:
            values["email"] = match.email
        if match.linkedin_url and not person.linkedin_url:
            values["linkedin_url"] = match.linkedin_url
    if not values:
        return person

    values["source"] = f"{person.source}+{provider}" if person.source else provider
    updated = await people_db.update_person(db, user_id=user_id, person_id=person_id, values=values)
    if updated is None:
        raise _PERSON_NOT_FOUND
    return updated


async def set_primary_contact(
    db: AsyncSession, *, user_id: UUID, company_id: UUID, person_id: UUID | None
) -> Company:
    """person_id=None clears the primary contact. A given id must belong to
    this company - a guessed id must not point a company's outreach target
    at someone else's data."""
    if person_id is not None:
        person = await people_db.get_person(db, user_id=user_id, person_id=person_id)
        if person is None or person.company_id != company_id:
            raise _PERSON_NOT_FOUND

    updated = await companies_db.update_company(
        db, user_id=user_id, company_id=company_id, values={"primary_contact_id": person_id}
    )
    if updated is None:
        raise _COMPANY_NOT_FOUND
    return updated
