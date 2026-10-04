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
from app.models.company import Company
from app.models.person import Person as PersonModel
from app.schemas.people import (
    PeopleOverview,
    PersonDetail,
    PersonListItem,
    PersonListResponse,
    PersonOut,
    PersonStage,
)
from app.services.connectors.enrichment import find_contact_info

_PERSON_NOT_FOUND = AppError("person_not_found", "Person not found", status_code=404)
_COMPANY_NOT_FOUND = AppError("company_not_found", "Company not found", status_code=404)
_OUTREACH_CLOSED = AppError(
    "outreach_closed", "Outreach is closed for this contact", status_code=409
)


async def get_overview(db: AsyncSession, *, user_id: UUID) -> PeopleOverview:
    counts, contacted = await people_db.overview_counts(db, user_id=user_id)
    return PeopleOverview(
        by_stage={stage.value: counts.get(stage.value, 0) for stage in PersonStage},
        contacted_people=contacted,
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


async def list_people(
    db: AsyncSession,
    *,
    user_id: UUID,
    stage: PersonStage | None,
    page: int,
    page_size: int,
    contacted_before: datetime | None = None,
    contacted_only: bool | None = None,
) -> PersonListResponse:
    rows, total = await people_db.list_people(
        db,
        user_id=user_id,
        stage=stage.value if stage else None,
        page=page,
        page_size=page_size,
        contacted_before=contacted_before,
        contacted_only=contacted_only,
    )
    items = [
        PersonListItem(**PersonOut.model_validate(person).model_dump(), company_domain=domain)
        for person, domain in rows
    ]
    return PersonListResponse(items=items, page=page, page_size=page_size, total=total)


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
