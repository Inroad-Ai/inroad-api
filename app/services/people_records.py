"""Business logic for persisted people records and their pipeline stage.
Distinct from services/people.py, which is the scraping tool that finds
them during a research run - this is what a user's own actions (stage
changes, picking a primary contact) go through afterward.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from uuid import UUID

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.db import companies as companies_db
from app.db import people as people_db
from app.models.company import Company
from app.models.person import Person as PersonModel
from app.schemas.people import (
    PersonDetail,
    PersonListItem,
    PersonListResponse,
    PersonOut,
    PersonStage,
)
from app.services.connectors import connections as connections_service
from app.services.connectors.apollo_enrichment import match_person
from app.utils.http_client import get_client

logger = logging.getLogger(__name__)

_PERSON_NOT_FOUND = AppError("person_not_found", "Person not found", status_code=404)
_COMPANY_NOT_FOUND = AppError("company_not_found", "Company not found", status_code=404)
_APOLLO_NOT_CONNECTED = AppError(
    "apollo_not_connected", "Connect your Apollo account first", status_code=400
)
_APOLLO_UNREACHABLE = AppError(
    "apollo_enrich_failed", "Could not reach Apollo. Try again in a moment.", status_code=502
)


def _should_set_contacted_at(current_contacted_at: datetime | None, new_stage: str) -> bool:
    """Set once and never overwritten, same rule
    services/companies.py::_should_set_contacted_at already applies to
    companies - re-entering 'contacted' later keeps the original timestamp."""
    return new_stage == PersonStage.contacted.value and current_contacted_at is None


async def get_person(db: AsyncSession, *, user_id: UUID, person_id: UUID) -> PersonModel:
    person = await people_db.get_person(db, user_id=user_id, person_id=person_id)
    if person is None:
        raise _PERSON_NOT_FOUND
    return person


async def list_people(
    db: AsyncSession, *, user_id: UUID, stage: PersonStage | None, page: int, page_size: int
) -> PersonListResponse:
    rows, total = await people_db.list_people(
        db,
        user_id=user_id,
        stage=stage.value if stage else None,
        page=page,
        page_size=page_size,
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
    "Find with Apollo" action, distinct from the automatic pass every
    research run makes over everyone still missing an email right after
    they're found (services/connectors/apollo_enrichment.enrich_missing_emails).
    Only ever fills a gap: an existing email/linkedin_url is never
    overwritten, and if Apollo has nothing new the person comes back
    unchanged rather than failing."""
    person = await get_person(db, user_id=user_id, person_id=person_id)
    company = await companies_db.get_company(db, user_id=user_id, company_id=person.company_id)
    if company is None:
        raise _PERSON_NOT_FOUND

    access_token = await connections_service.get_valid_apollo_access_token(db, user_id=user_id)
    if access_token is None:
        raise _APOLLO_NOT_CONNECTED

    try:
        match = await match_person(
            name=person.name,
            organization_name=company.homepage_title,
            domain=company.domain,
            access_token=access_token,
            client=get_client(),
        )
    except httpx.HTTPStatusError as exc:
        # Apollo was reached and answered - a 4xx here is essentially always
        # the connected account's OAuth app missing the scope for this
        # endpoint (see docs.apollo.io/reference/people-enrichment), not a
        # transient outage, so this is worth a distinct, actionable message
        # rather than folding into the generic unreachable case below.
        logger.warning(
            "apollo rejected the match request for person %s: %s %s",
            person_id,
            exc.response.status_code,
            exc.response.text,
        )
        raise AppError(
            "apollo_enrich_rejected",
            f"Apollo rejected this request ({exc.response.status_code}). Usually this means "
            "either the connected OAuth app is missing the scope for this endpoint, or the "
            "connected Apollo account's plan doesn't include API access to People Enrichment "
            "(Apollo gates raw API calls above its lower plan tiers, separate from the "
            "no-code Zapier/CRM integrations). Check both in Apollo before retrying.",
            status_code=502,
        ) from exc
    except httpx.HTTPError as exc:
        logger.warning("apollo was unreachable while enriching person %s: %s", person_id, exc)
        raise _APOLLO_UNREACHABLE from exc

    values: dict[str, object] = {}
    if match.email and not person.email:
        values["email"] = match.email
    if match.linkedin_url and not person.linkedin_url:
        values["linkedin_url"] = match.linkedin_url
    if not values:
        return person

    values["source"] = f"{person.source}+apollo" if person.source else "apollo"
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
