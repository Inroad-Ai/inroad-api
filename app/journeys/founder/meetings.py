"""The call with one customer and what they decided. A customer here is a saved
founder contact; its person row carries the call and the stage."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.db import companies as companies_db
from app.db import meetings as meetings_db
from app.journeys.founder import service
from app.journeys.founder.schemas import FounderIntent
from app.models.person import Person
from app.outreach_auto import queue
from app.pipelines.founder_customers.db import founder_contacts as contacts_db
from app.pipelines.founder_customers.db import founder_deals as deals_db
from app.pipelines.founder_customers.models.founder_contact import FounderContact
from app.pipelines.founder_customers.schemas.calls import (
    FounderCallOut,
    FounderCallSummary,
    FounderDealIn,
    FounderDealOut,
    TimelineStep,
)
from app.pipelines.founder_customers.schemas.founder import Customer, FounderProduct
from app.pipelines.founder_customers.schemas.outreach import CustomerSite
from app.pipelines.founder_customers.services import call_prep, learnt
from app.pipelines.founder_customers.services.outreach_contacts import customer_key, host_of
from app.schemas.company import CompanyStage
from app.schemas.meeting import Meeting
from app.schemas.people import PersonStage
from app.services import companies as companies_service
from app.services import people_records
from app.services.meetings import core

_NOT_FOUND = AppError(
    "founder_contact_not_found", "We couldn't find that customer.", status_code=404
)
_NOT_ENOUGH = AppError(
    "not_enough_known",
    "We do not know enough about this company to prepare you yet.",
    status_code=409,
)


@dataclass(frozen=True)
class Found:
    contact: FounderContact
    person: Person
    product_name: str
    customer: Customer


async def find(db: AsyncSession, *, user_id: UUID, goal_id: UUID, person_id: UUID) -> Found:
    """`person_id` may also be the id of a saved company the founder wrote to:
    the deals board knows those by company."""
    await service._founder_goal(db, user_id=user_id, goal_id=goal_id)
    rows = await contacts_db.list_rows(db, user_id=user_id, goal_id=goal_id, person_id=person_id)
    if not rows:
        company = await companies_db.get_company(
            db, user_id=user_id, company_id=person_id, goal_id=goal_id
        )
        if company is not None:
            rows = [
                row
                for row in await contacts_db.list_rows(db, user_id=user_id, goal_id=goal_id)
                if host_of(row[0].customer.get("url")) == company.domain
            ]
    if not rows:
        raise _NOT_FOUND
    # Newest first.
    contact, person, product_name = rows[0]
    return Found(contact, person, product_name, Customer.model_validate(contact.customer))


async def _product(db: AsyncSession, *, found: Found) -> FounderProduct:
    product = await service.get_product(
        db,
        user_id=found.contact.user_id,
        goal_id=found.contact.goal_id,
        product_id=found.contact.product_id,
    )
    return FounderIntent.model_validate(product.intent).to_profile().product


async def prepare(db: AsyncSession, *, found: Found) -> Meeting:
    person = found.person
    await core.get_meeting(db, user_id=person.user_id, person_id=person.id)
    site = CustomerSite.model_validate(found.contact.site) if found.contact.site else None
    facts = call_prep.customer_facts(found.customer, site)
    if not facts:
        raise _NOT_ENOUGH
    product = await _product(db, found=found)
    about = {"name": person.name, "customer": found.customer, "facts": facts, "product": product}
    return await core.write_prep(
        db, person=person, prompt=call_prep.prompt(**about), brief=call_prep.brief(**about)
    )


async def _similar_count(db: AsyncSession, *, found: Found) -> int:
    contact = found.contact
    try:
        latest = await service.get_latest_run(
            db, user_id=contact.user_id, goal_id=contact.goal_id, product_id=contact.product_id
        )
    except AppError as error:
        if error.code != "run_not_found":
            raise
        # No search of this product is on record, so there is nothing to count.
        return 0
    rows = await contacts_db.list_rows(db, user_id=contact.user_id, goal_id=contact.goal_id)
    written = {row.customer_key for row, _, _ in rows if row.product_id == contact.product_id}
    return sum(
        item.customer_type == found.customer.customer_type and customer_key(item) not in written
        for item in latest.customers
    )


async def page(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, person_id: UUID
) -> FounderCallOut:
    found = await find(db, user_id=user_id, goal_id=goal_id, person_id=person_id)
    customer, person = found.customer, found.person
    person_id = person.id
    meeting = await meetings_db.get_meeting(db, user_id=user_id, person_id=person_id)
    deal = await deals_db.get_deal(db, user_id=user_id, person_id=person_id)
    drafts = (
        await contacts_db.drafts_by_person(
            db, user_id=user_id, goal_id=goal_id, person_ids=[person_id]
        )
    ).get(person_id, [])
    sent = sorted(d.sent_at for d in drafts if d.sent_at)
    won = deal is not None and deal.result == "won"
    found_at = customer.found_at or person.first_found_at or found.contact.created_at

    steps = [TimelineStep(key="found", at=found_at, detail=customer.why)]
    first_sent = sent[0] if sent else person.contacted_at
    if first_sent:
        steps.append(TimelineStep(key="sent", at=first_sent))
    if person.replied_at:
        steps.append(TimelineStep(key="answered", at=person.replied_at))
    if meeting is not None and meeting.status == "done":
        steps.append(
            TimelineStep(
                key="call", at=meeting.starts_at, detail=f"{meeting.duration_minutes} minutes"
            )
        )
    if won:
        steps.append(TimelineStep(key="won", at=deal.decided_at, detail=deal.agreed))

    return FounderCallOut(
        person_id=person.id,
        product_id=found.contact.product_id,
        product_name=found.product_name,
        company=customer.name,
        website=customer.url,
        why=customer.why,
        name=person.name,
        title=person.title,
        email=person.email,
        named_buyer=customer.contact.person is not None,
        proofs=customer.proof,
        meeting=Meeting.model_validate(meeting) if meeting else None,
        deal=FounderDealOut.model_validate(deal) if deal else None,
        timeline=sorted(steps, key=lambda step: step.at),
        messages_sent=len(sent),
        days_to_yes=max((deal.decided_at.date() - found_at.date()).days, 0) if won else None,
        customer_number=await deals_db.won_count(
            db, user_id=user_id, goal_id=goal_id, until=deal.decided_at
        )
        if won
        else None,
        similar_count=await _similar_count(db, found=found) if won else 0,
        learnt=await learnt.learnt(
            db,
            user_id=user_id,
            goal_id=goal_id,
            why=customer.why,
            meeting=meeting,
        )
        if won
        else None,
    )


async def _stop_queued(db: AsyncSession, *, user_id: UUID, person_id: UUID) -> None:
    """A customer who said yes gets no follow-up that was already waiting."""
    for draft, person, _, _ in await queue.list_queued(db, user_id=user_id):
        if person.id == person_id:
            await queue.cancel_one(db, user_id=user_id, draft_id=draft.id)
    await db.commit()


async def decide(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, person_id: UUID, body: FounderDealIn
) -> FounderCallOut:
    found = await find(db, user_id=user_id, goal_id=goal_id, person_id=person_id)
    person_id = found.person.id
    existing = await deals_db.get_deal(db, user_id=user_id, person_id=person_id)
    was_won = existing is not None and existing.result == "won"
    company = await _company(db, found=found)
    previous = existing.previous_stage if was_won else found.person.stage
    previous_company = existing.previous_company_stage if was_won else company and company[1]
    # A second "yes" keeps the day they first said it.
    decided_at = existing.decided_at if was_won and body.result == "won" else datetime.now(UTC)
    reason = None
    if body.result == "no":
        if body.reason is not None:
            reason = " ".join(body.reason.split()) or None
        elif existing is not None and existing.result == "no":
            reason = existing.lost_reason
    await deals_db.upsert_deal(
        db,
        user_id=user_id,
        goal_id=goal_id,
        person_id=person_id,
        result=body.result,
        agreed=(body.agreed or "").strip() or None,
        previous_stage=previous,
        previous_company_stage=previous_company,
        decided_at=decided_at,
        lost_reason=reason,
    )
    if body.result == "won":
        await _move(db, found=found, stage=PersonStage.closed)
        if company:
            await _move_company(db, found=found, company_id=company[0], stage=CompanyStage.closed)
        await _stop_queued(db, user_id=user_id, person_id=person_id)
    elif was_won:
        await _restore(db, found=found, person=previous, company=previous_company)
    return await page(db, user_id=user_id, goal_id=goal_id, person_id=person_id)


async def undo(db: AsyncSession, *, user_id: UUID, goal_id: UUID, person_id: UUID) -> None:
    found = await find(db, user_id=user_id, goal_id=goal_id, person_id=person_id)
    deal = await deals_db.get_deal(db, user_id=user_id, person_id=found.person.id)
    if deal is None:
        return
    person, company, was_won = (
        deal.previous_stage,
        deal.previous_company_stage,
        deal.result == "won",
    )
    await deals_db.delete_deal(db, user_id=user_id, person_id=found.person.id)
    if was_won:
        await _restore(db, found=found, person=person, company=company)


async def _company(db: AsyncSession, *, found: Found) -> tuple[UUID, str] | None:
    """The saved company of this customer's website, when there is one."""
    saved = await companies_db.ids_by_domain(
        db, user_id=found.person.user_id, goal_id=found.person.goal_id
    )
    return saved.get(host_of(found.customer.url) or "")


async def _restore(db: AsyncSession, *, found: Found, person: str, company: str | None) -> None:
    await _move(db, found=found, stage=PersonStage(person))
    saved = await _company(db, found=found)
    if saved and company:
        await _move_company(db, found=found, company_id=saved[0], stage=CompanyStage(company))


async def _move_company(
    db: AsyncSession, *, found: Found, company_id: UUID, stage: CompanyStage
) -> None:
    await companies_service.update_stage(
        db,
        user_id=found.person.user_id,
        goal_id=found.person.goal_id,
        company_id=company_id,
        new_stage=stage,
    )


async def _move(db: AsyncSession, *, found: Found, stage: PersonStage) -> None:
    await people_records.update_person_stage(
        db,
        user_id=found.person.user_id,
        goal_id=found.person.goal_id,
        person_id=found.person.id,
        new_stage=stage,
    )


async def calls(db: AsyncSession, *, user_id: UUID, goal_id: UUID) -> list[FounderCallSummary]:
    await service._founder_goal(db, user_id=user_id, goal_id=goal_id)
    return [
        FounderCallSummary(
            person_id=person_id,
            starts_at=meeting.starts_at if meeting else None,
            meeting_status=meeting.status if meeting else None,
            result=deal.result if deal else None,
            lost_reason=deal.lost_reason if deal else None,
        )
        for person_id, meeting, deal in await deals_db.calls(db, user_id=user_id, goal_id=goal_id)
    ]
