"""Business logic for persisted people records and their pipeline stage.
Distinct from services/people.py, which is the scraping tool that finds
them during a research run - this is what a user's own actions (stage
changes, picking a primary contact) go through afterward.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.db import companies as companies_db
from app.db import people as people_db
from app.models.company import Company
from app.models.person import Person as PersonModel
from app.outreach_evidence import badge as evidence_badge
from app.schemas.dossier import EmailStatus
from app.schemas.people import (
    PersonDetail,
    PersonListItem,
    PersonListResponse,
    PersonOut,
    PersonStage,
)
from app.services.connectors.enrichment import find_contact_info

_PERSON_NOT_FOUND = AppError("person_not_found", "Person not found", status_code=404)
_COMPANY_NOT_FOUND = AppError("company_not_found", "Company not found", status_code=404)
_NOT_NOW = AppError(
    "person_not_now",
    "You set this person to not now. Undo that to write to them.",
    status_code=409,
)
_OUTREACH_CLOSED = AppError(
    "outreach_closed", "Outreach is closed for this contact", status_code=409
)


def _should_set_contacted_at(current_contacted_at: datetime | None, new_stage: str) -> bool:
    """Set once and never overwritten, same rule
    services/companies.py::_should_set_contacted_at already applies to
    companies - re-entering 'contacted' later keeps the original timestamp."""
    return new_stage == PersonStage.contacted.value and current_contacted_at is None


async def get_person(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, person_id: UUID, for_update: bool = False
) -> PersonModel:
    """Return one owned contact, optionally holding its row lock until the
    current transaction completes."""
    person = await people_db.get_person(
        db, user_id=user_id, person_id=person_id, for_update=for_update, goal_id=goal_id
    )
    if person is None:
        raise _PERSON_NOT_FOUND
    return person


def ensure_not_paused(person: PersonModel) -> None:
    """Only a meet people person can be set to not now."""
    if person.not_now_since is not None:
        raise _NOT_NOW


def ensure_outreach_open(person: PersonModel) -> None:
    """Reject outreach mutations for contacts marked closed or not now."""
    ensure_not_paused(person)
    if person.stage == PersonStage.closed.value:
        raise _OUTREACH_CLOSED


async def list_people(
    db: AsyncSession,
    *,
    user_id: UUID,
    goal_id: UUID,
    stage: PersonStage | None,
    page: int,
    page_size: int,
) -> PersonListResponse:
    rows, total = await people_db.list_people(
        db,
        user_id=user_id,
        stage=stage.value if stage else None,
        page=page,
        page_size=page_size,
        goal_id=goal_id,
    )
    evidence = await evidence_badge.badges(
        db, user_id=user_id, goal_id=goal_id, people=[person for person, _ in rows]
    )
    items = [
        PersonListItem(
            **PersonOut.model_validate(person).model_dump(),
            company_domain=domain,
            evidence=evidence[person.id],
        )
        for person, domain in rows
    ]
    return PersonListResponse(items=items, page=page, page_size=page_size, total=total)


async def get_person_detail(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, person_id: UUID
) -> PersonDetail:
    """The person's own row plus enough about their company to show context
    and link back to it - the contacts board's profile view, same "derived
    onto the detail shape" treatment CompanyDetail gives latest_research."""
    person = await get_person(db, user_id=user_id, person_id=person_id, goal_id=goal_id)
    company = await companies_db.get_company(
        db, user_id=user_id, company_id=person.company_id, goal_id=goal_id
    )
    if company is None:
        raise _PERSON_NOT_FOUND
    return PersonDetail(
        **PersonOut.model_validate(person).model_dump(),
        company_domain=company.domain,
        company_homepage_title=company.homepage_title,
    )


async def update_person_stage(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, person_id: UUID, new_stage: PersonStage
) -> PersonModel:
    current = await get_person(db, user_id=user_id, person_id=person_id, goal_id=goal_id)

    values: dict[str, object] = {"stage": new_stage.value}
    if _should_set_contacted_at(current.contacted_at, new_stage.value):
        values["contacted_at"] = datetime.now(UTC)
    if new_stage is PersonStage.replied and current.replied_at is None:
        values["replied_at"] = datetime.now(UTC)
    elif new_stage in (PersonStage.found, PersonStage.contacted):
        values["replied_at"] = None

    updated = await people_db.update_person(
        db, user_id=user_id, person_id=person_id, values=values, goal_id=goal_id
    )
    if updated is None:
        raise _PERSON_NOT_FOUND
    return updated


@dataclass(frozen=True)
class EnrichResult:
    person: PersonModel
    found: bool


async def enrich_person(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, person_id: UUID
) -> EnrichResult:
    """On-demand, one person at a time - the person profile page's own
    "Find contact info" action, distinct from the automatic pass every
    research run makes over everyone still missing an email right after
    they're found (services/connectors/enrichment.enrich_missing_contacts).
    Tries every connector the caller has connected, in priority order (see
    connectors/enrichment.py). Only ever fills a gap: an existing
    email/linkedin_url is never overwritten (a bounced email counts as a
    gap, but the same address is never put back). If nothing connected has
    anything new the person comes back unchanged with found=False."""
    person = await get_person(db, user_id=user_id, person_id=person_id, goal_id=goal_id)
    if person.company_id is None:
        # Someone a meet people search found: the organization is what their page said.
        organization_name, domain = person.org_name, person.org_domain
    else:
        company = await companies_db.get_company(
            db, user_id=user_id, company_id=person.company_id, goal_id=goal_id
        )
        if company is None:
            raise _PERSON_NOT_FOUND
        organization_name, domain = company.homepage_title, company.domain

    match, provider = await find_contact_info(
        db,
        user_id=user_id,
        name=person.name,
        organization_name=organization_name,
        domain=domain,
    )

    values: dict[str, object] = {}
    if match is not None:
        bounced = person.email_status == EmailStatus.bounced.value
        if match.email and (not person.email or bounced) and match.email != person.email:
            values.update(
                email=match.email,
                email_status=(match.email_status or EmailStatus.unknown).value,
                email_confidence=match.email_confidence,
                email_provider=provider,
                email_checked_at=datetime.now(UTC),
            )
        if match.linkedin_url and not person.linkedin_url:
            values["linkedin_url"] = match.linkedin_url
    found = bool(values)
    # A meet people lookup that gave no address is kept too, so we can say we looked.
    if person.company_id is None and "email" not in values:
        values["email_checked_at"] = datetime.now(UTC)
    if not values:
        return EnrichResult(person=person, found=False)

    if found:
        values["source"] = f"{person.source}+{provider}" if person.source else provider
    updated = await people_db.update_person(
        db, user_id=user_id, person_id=person_id, values=values, goal_id=goal_id
    )
    if updated is None:
        raise _PERSON_NOT_FOUND
    return EnrichResult(person=updated, found=found)


async def set_primary_contact(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, company_id: UUID, person_id: UUID | None
) -> Company:
    """person_id=None clears the primary contact. A given id must belong to
    this company - a guessed id must not point a company's outreach target
    at someone else's data."""
    if person_id is not None:
        person = await people_db.get_person(
            db, user_id=user_id, person_id=person_id, goal_id=goal_id
        )
        if person is None or person.company_id != company_id:
            raise _PERSON_NOT_FOUND

    updated = await companies_db.update_company(
        db,
        user_id=user_id,
        company_id=company_id,
        values={"primary_contact_id": person_id},
        goal_id=goal_id,
    )
    if updated is None:
        raise _COMPANY_NOT_FOUND
    return updated
