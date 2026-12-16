"""What the user found out reaching a person: the address bounced, it was
the wrong person, or nobody replied. Each outcome is logged with the
person's source and email trust (db/person_outcomes.py) and changes what is
picked next."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.db import companies as companies_db
from app.db import people as people_db
from app.db import person_outcomes as outcomes_db
from app.models.person import Person as PersonModel
from app.schemas.dossier import EmailStatus
from app.schemas.people import PersonOutcomeValue
from app.services import contacts as contacts_service
from app.services import people_records as people_records_service
from app.services.people_records import get_person

_BOUNCED = PersonOutcomeValue.bounced.value
_WRONG_PERSON = PersonOutcomeValue.wrong_person.value


async def set_outcome(
    db: AsyncSession,
    *,
    user_id: UUID,
    goal_id: UUID,
    person_id: UUID,
    outcome: PersonOutcomeValue | None,
) -> PersonModel:
    """None clears the current outcome, logging nothing, and undoes its
    effects: a bounced address gets the status it had before back, a person
    marked wrong is eligible to be picked again, and is made the company's
    primary contact again when they were it and nobody else was chosen since
    (see _should_restore). Setting the outcome a person
    already has changes nothing. Picks are re-chosen at once whenever the
    wrong-person set changed."""
    person = await get_person(
        db, user_id=user_id, person_id=person_id, for_update=True, goal_id=goal_id
    )
    wanted = outcome.value if outcome else None
    if person.outcome == wanted:
        return person

    values: dict[str, object] = await _undo(db, user_id=user_id, person=person, goal_id=goal_id)
    # A meet people person has no company, so no contact pick to redo.
    has_company = person.company_id is not None
    repick = has_company and person.outcome == _WRONG_PERSON
    restored_status = values.get("email_status", person.email_status)
    restore = repick and await _should_restore(db, user_id=user_id, person=person, goal_id=goal_id)

    if wanted is not None:
        was_primary = (
            has_company
            and wanted == _WRONG_PERSON
            and await _is_primary(db, user_id=user_id, person=person, goal_id=goal_id)
        )
        await outcomes_db.insert_outcome(
            db,
            user_id=user_id,
            person=person,
            outcome=wanted,
            email_status=restored_status,
            was_primary=was_primary,
            goal_id=goal_id,
        )
        values.update(outcome=wanted, outcome_at=datetime.now(UTC))
        if wanted == _BOUNCED and person.email:
            values["email_status"] = EmailStatus.bounced.value
        if wanted == _WRONG_PERSON and has_company:
            repick = True
            values.update(contact_rank=None, contact_reason=None, contact_fallback=False)
            await _release_primary(db, user_id=user_id, person=person, goal_id=goal_id)

    updated = await people_db.update_person(
        db, user_id=user_id, person_id=person_id, values=values, commit=False, goal_id=goal_id
    )
    if repick:
        await contacts_service.repick_contacts(
            db, user_id=user_id, company_id=person.company_id, goal_id=goal_id
        )
    if restore:
        await people_records_service.set_primary_contact(
            db, user_id=user_id, company_id=person.company_id, person_id=person.id, goal_id=goal_id
        )
    await db.commit()
    await db.refresh(updated)
    return updated


async def _undo(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, person: PersonModel
) -> dict[str, object]:
    """The column changes that clear the person's current outcome."""
    if person.outcome is None:
        return {}
    values: dict[str, object] = {"outcome": None, "outcome_at": None}
    if person.outcome == _BOUNCED and person.email_status == EmailStatus.bounced.value:
        logged = await outcomes_db.latest_outcome(
            db, user_id=user_id, person_id=person.id, outcome=_BOUNCED, goal_id=goal_id
        )
        values["email_status"] = logged.email_status if logged else None
    return values


async def _is_primary(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, person: PersonModel
) -> bool:
    company = await companies_db.get_company(
        db, user_id=user_id, company_id=person.company_id, goal_id=goal_id
    )
    return company is not None and company.primary_contact_id == person.id


async def _should_restore(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, person: PersonModel
) -> bool:
    """True when clearing a wrong_person outcome should make the person the
    company's primary contact again: they were the primary when marked, and
    the primary has not been chosen by the user since. Nothing records who
    set the primary, so "chosen by the user" is inferred: the primary is
    unset, or is the person the picker ranks first (what the re-pick put
    there when the marked person was released). A primary the picker does
    not rank first was set with Set as contact, and is left alone. If the
    user chose the very person the picker also ranks first, that is
    indistinguishable from the automatic pick and is replaced."""
    if person.outcome != _WRONG_PERSON:
        return False
    logged = await outcomes_db.latest_outcome(
        db, user_id=user_id, person_id=person.id, outcome=_WRONG_PERSON, goal_id=goal_id
    )
    if logged is None or not logged.was_primary:
        return False
    company = await companies_db.get_company(
        db, user_id=user_id, company_id=person.company_id, goal_id=goal_id
    )
    if company is None:
        return False
    if company.primary_contact_id is None:
        return True
    current = await people_db.get_person(
        db, user_id=user_id, person_id=company.primary_contact_id, goal_id=goal_id
    )
    return current is not None and current.contact_rank == 1 and not current.contact_fallback


async def _release_primary(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, person: PersonModel
) -> None:
    """The company's outreach target is no longer this person; the re-pick
    sets the next one."""
    company = await companies_db.get_company(
        db, user_id=user_id, company_id=person.company_id, goal_id=goal_id
    )
    if company is not None and company.primary_contact_id == person.id:
        company.primary_contact_id = None
