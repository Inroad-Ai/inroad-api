"""Who to contact at a saved company, chosen after each research
(contact_picker), and the user's own Hunter or Apollo lookup for the first
pick. The same for a matched company and a pasted link."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from uuid import UUID

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.db import companies as companies_db
from app.db import people as people_db
from app.db import research_run as research_run_db
from app.models.company import Company
from app.models.person import Person as PersonModel
from app.pipelines.state import ProfileSnapshot
from app.schemas.dossier import (
    CompanyDossier,
    EmailStatus,
    PeopleResult,
    Person,
    RolePosting,
)
from app.services import contact_picker, other_office, people_search, role_fit
from app.services.connectors import enrichment, enrichment_budget, hunter
from app.services.people_records import enrich_person
from app.services.profile import find_snapshot
from app.utils.http_client import get_client

logger = logging.getLogger(__name__)
_NOT_PICKED_KINDS = frozenset({"board", "advisor"})
# Hunter departments to search, by the role's department: its own team,
# leadership and the people who hire.
_HUNTER_DEPARTMENTS = {
    "engineering": ("it", "management", "executive", "hr"),
    "data": ("it", "research", "management", "executive", "hr"),
    "design": ("design", "management", "executive", "hr"),
    "product": ("product", "management", "executive", "hr"),
    "sales": ("sales", "management", "executive", "hr"),
    "support": ("support", "management", "executive", "hr"),
    "finance": ("finance", "management", "executive", "hr"),
    "marketing": ("marketing", "communication", "management", "executive", "hr"),
    "legal": ("legal", "management", "executive", "hr"),
    "operations": ("operations", "management", "executive", "hr"),
    "healthcare": ("health", "management", "executive", "hr"),
    "education": ("education", "management", "executive", "hr"),
}
_HUNTER_HIRING = ("management", "executive", "hr")
_HUNTER_NOT_CONNECTED = AppError(
    "hunter_not_connected",
    "Connect Hunter on the Integrations page to search for more people.",
    status_code=400,
)
_COMPANY_NOT_FOUND = AppError("company_not_found", "Company not found", status_code=404)
_NOT_RESEARCHED = AppError(
    "company_not_researched", "Research this company first.", status_code=409
)


async def choose_contacts(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, company: Company, dossier: CompanyDossier
) -> None:
    """Runs inside save_research_result's transaction and does not commit.
    The people a pick adds (named in a posting, or a leader the team page
    did not list) are saved with the company's other people. Anyone the user
    marked as the wrong person is never picked; outcomes are never touched."""
    profile = await find_snapshot(db, user_id=user_id)
    postings = dossier.hiring.role_postings if dossier.hiring else []
    role = target_role(company.matched_role_title, profile, postings)
    if role is None:
        return
    people = list(dossier.people.people) if dossier.people else []
    # Research never lists who the web search found: without them it would drop the pick.
    named = {person.name.lower() for person in people}
    people += [
        _as_person(row)
        for row in await people_db.list_people_for_company(
            db, user_id=user_id, company_id=company.id, goal_id=goal_id
        )
        if row.source == people_search.SOURCE and row.name.lower() not in named
    ]
    not_picked = frozenset(p.name for p in dossier.sourced_people if p.kind in _NOT_PICKED_KINDS)
    wrong_people = await people_db.wrong_person_names(
        db, user_id=user_id, company_id=company.id, goal_id=goal_id
    )
    facts = company.match_facts or {}
    elsewhere = other_office.names(
        [*people, *dossier.leadership],
        domain=company.domain,
        place=facts.get("place"),
        workplace=facts.get("workplace"),
    )
    choice = contact_picker.choose(
        role=role,
        people=people,
        leaders=dossier.leadership,
        postings=postings,
        size_text=dossier.profile.company_size if dossier.profile else None,
        open_roles=dossier.hiring.open_roles if dossier.hiring else None,
        excluded_names=not_picked | wrong_people | elsewhere,
    )
    listed = {person.name.lower() for person in people}
    added = [pick.person for pick in choice.picks if pick.person.name.lower() not in listed]
    if added:
        await people_db.upsert_people(
            db, user_id=user_id, company_id=company.id, people=added, goal_id=goal_id
        )
    rows = await people_db.list_people_for_company(
        db, user_id=user_id, company_id=company.id, goal_id=goal_id
    )
    by_name = {row.name.lower(): row for row in rows}
    chosen = [(by_name.get(pick.person.name.lower()), pick.reason) for pick in choice.picks]
    picks = [
        (row.id, people_search.reason(reason, row, domain=company.domain))
        for row, reason in chosen
        if row
    ]
    await people_db.set_contact_picks(
        db,
        user_id=user_id,
        company_id=company.id,
        picks=picks,
        fallback=choice.fallback,
        goal_id=goal_id,
    )
    # A way in is shown, never made the company's outreach target by itself.
    if company.primary_contact_id is None and picks and not choice.fallback:
        company.primary_contact_id = picks[0][0]


def target_role(
    matched_role: str | None, profile: ProfileSnapshot | None, postings: list[RolePosting]
) -> str | None:
    """The matched posting's title; for a pasted link, the open job that fits
    the person and is closest to their target roles, else the closest job of
    a kind they target, else their first target role."""
    if matched_role:
        return matched_role
    if profile is None:
        return None
    fitting = role_fit.fitting_roles(profile, postings)
    if fitting:
        return fitting[0].title
    nearest = role_fit.closest_role(profile, postings)
    if nearest is not None:
        return nearest.title
    return profile.target_roles[0] if profile.target_roles else None


def search_title(
    company: Company, dossier: CompanyDossier | None, profile: ProfileSnapshot | None
) -> str | None:
    postings = dossier.hiring.role_postings if dossier and dossier.hiring else []
    role = target_role(company.matched_role_title, profile, postings)
    if role is None:
        return None
    return contact_picker.choose(
        role=role,
        people=dossier.people.people if dossier and dossier.people else [],
        leaders=dossier.leadership if dossier else [],
        postings=postings,
        size_text=dossier.profile.company_size if dossier and dossier.profile else None,
        open_roles=dossier.hiring.open_roles if dossier and dossier.hiring else None,
    ).search_title


async def enrich_first_pick(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, company_id: UUID
) -> None:
    """Spends one lookup of the user's own Hunter or Apollo credits, on the
    first pick only, when it has no email and decides on the hire (a way in
    is not worth a credit). Everyone else is on demand."""
    rows = await people_db.list_people_for_company(
        db, user_id=user_id, company_id=company_id, goal_id=goal_id
    )
    first = next((row for row in rows if row.contact_rank == 1), None)
    if first is None or first.contact_fallback:
        return
    # A bounced address is no address: look for another.
    if first.email and first.email_status != EmailStatus.bounced.value:
        return
    credentials = await enrichment.resolve_credentials(db, user_id=user_id)
    if not credentials:
        return
    try:
        await enrich_person(db, user_id=user_id, person_id=first.id, goal_id=goal_id)
    except AppError as exc:
        # The research is saved either way; the user can retry from the person page.
        logger.warning("first-pick enrichment failed: %s", exc.code)


async def find_more_contacts(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, company_id: UUID
) -> None:
    """On demand: one Hunter domain search with the user's own key, for the
    departments that hire for their role, then who to contact is chosen
    again over everyone known. Never runs on its own: it spends credits."""
    company = await companies_db.get_company(
        db, user_id=user_id, company_id=company_id, goal_id=goal_id
    )
    if company is None:
        raise _COMPANY_NOT_FOUND
    runs, _count = await research_run_db.list_research_runs(
        db, user_id=user_id, company_id=company_id, limit=1, goal_id=goal_id
    )
    if not runs:
        raise _NOT_RESEARCHED
    credentials = await enrichment.resolve_credentials(db, user_id=user_id)
    if "hunter" not in credentials:
        raise _HUNTER_NOT_CONNECTED
    await enrichment_budget.spend_lookup(db, user_id=user_id)
    dossier = CompanyDossier.model_validate(runs[0].raw_response)
    profile = await find_snapshot(db, user_id=user_id)
    postings = dossier.hiring.role_postings if dossier.hiring else []
    role = target_role(company.matched_role_title, profile, postings) or "Software Engineer"
    try:
        found = await hunter.domain_search(
            domain=company.domain,
            departments=_HUNTER_DEPARTMENTS.get(contact_picker.department(role), _HUNTER_HIRING),
            api_key=credentials["hunter"],
            client=get_client(),
        )
    except httpx.HTTPStatusError as exc:
        raise AppError(
            "enrichment_failed",
            f"Hunter rejected this request ({exc.response.status_code}).",
            status_code=502,
        ) from exc
    except httpx.HTTPError as exc:
        raise AppError("enrichment_failed", "Could not reach Hunter.", status_code=502) from exc

    rows = await people_db.list_people_for_company(
        db, user_id=user_id, company_id=company_id, goal_id=goal_id
    )
    known = [_as_person(row) for row in rows]
    listed = {person.name.lower() for person in known}
    checked_at = datetime.now(UTC)
    new = [
        Person(
            name=contact.name,
            role_category=contact_picker.role_category(contact.title),
            title=contact.title,
            email=contact.email,
            linkedin_url=contact.linkedin_url,
            source="hunter",
            email_status=contact.email_status,
            email_confidence=contact.email_confidence,
            email_provider=contact.provider,
            email_checked_at=checked_at,
        )
        for contact in found
        if contact.name.lower() not in listed
    ]
    if new:
        await people_db.upsert_people(
            db, user_id=user_id, company_id=company_id, people=new, goal_id=goal_id
        )
    everyone = dossier.model_copy(update={"people": PeopleResult(people=known + new)})
    await choose_contacts(db, user_id=user_id, company=company, dossier=everyone, goal_id=goal_id)
    await db.commit()


async def repick_contacts(
    db: AsyncSession,
    *,
    user_id: UUID,
    goal_id: UUID,
    company_id: UUID,
    unread: CompanyDossier | None = None,
) -> None:
    """Chooses who to contact again over everyone stored, from the latest
    research. Does not commit. Nothing to choose from before the first
    research, unless `unread` stands in for a company that could not be read."""
    company = await companies_db.get_company(
        db, user_id=user_id, company_id=company_id, goal_id=goal_id
    )
    if company is None:
        raise _COMPANY_NOT_FOUND
    runs, _count = await research_run_db.list_research_runs(
        db, user_id=user_id, company_id=company_id, limit=1, goal_id=goal_id
    )
    if not runs and unread is None:
        return
    dossier = CompanyDossier.model_validate(runs[0].raw_response) if runs else unread
    rows = await people_db.list_people_for_company(
        db, user_id=user_id, company_id=company_id, goal_id=goal_id
    )
    everyone = dossier.model_copy(
        update={"people": PeopleResult(people=[_as_person(row) for row in rows])}
    )
    await choose_contacts(db, user_id=user_id, company=company, dossier=everyone, goal_id=goal_id)


def _as_person(row: PersonModel) -> Person:
    return Person(
        name=row.name,
        role_category=row.role_category,
        title=row.title,
        email=row.email,
        linkedin_url=row.linkedin_url,
        source=row.source or "company-site",
        source_url=row.source_url,
    )
