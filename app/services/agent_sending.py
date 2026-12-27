"""What agents may do with sending: send a message the person approved in
Ask, word for word, through the one Gmail send path, and list the sent
messages that went quiet and are worth a follow-up, as the governor decides."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.core.settings import settings
from app.db import outreach as outreach_db
from app.goals import db as goals_db
from app.journeys.loader import load
from app.journeys.registry import get_journey
from app.models.company import Company
from app.models.outreach_draft import OutreachDraft
from app.models.person import Person
from app.outreach_evidence import db as evidence_db
from app.outreach_evidence.facts import build_facts
from app.outreach_evidence.schemas import Strength
from app.outreach_governor import service as governor_service
from app.outreach_governor.rules import Action, Decision, Mailbox, next_step
from app.pipelines.meet_people.models.meet_people import PersonSource
from app.schemas.company import CompanyStage
from app.schemas.people import PersonOutcomeValue, PersonStage
from app.services import outreach_gmail, outreach_meet, people_records
from app.services import settings as settings_service
from app.services.connectors.gmail_api import GmailSend

_ALREADY_SENT = AppError("outreach_already_sent", "This message was already sent.", status_code=409)
_PREVIOUS_NOT_SENT = AppError(
    "previous_message_not_sent",
    "Send the earlier message first; a follow-up only follows a sent message.",
    status_code=409,
)
# A reply the person marked (on the company or the person) ends the thread.
_ANSWERED = (
    CompanyStage.responded.value,
    CompanyStage.interviewing.value,
    CompanyStage.closed.value,
    CompanyStage.rejected.value,
)


@dataclass
class QuietThread:
    person_id: UUID
    person_name: str
    person_title: str | None
    domain: str | None
    company_name: str | None
    last_subject: str
    last_body: str
    days_quiet: int
    next_sequence: int


async def send_approved(
    db: AsyncSession,
    *,
    user_id: UUID,
    goal_id: UUID,
    person_id: UUID,
    sequence_index: int,
    subject: str,
    body: str,
) -> GmailSend:
    """Saves the approved text as the draft for that step, then sends it. The
    send path re-checks everything (closed contact, address, Gmail, do not
    contact, daily cap) and refuses a second send of the same step."""
    person = await people_records.get_person(
        db, user_id=user_id, goal_id=goal_id, person_id=person_id
    )
    people_records.ensure_not_paused(person)
    await outreach_meet.ensure_email(db, user_id=user_id, goal_id=goal_id, person=person)
    drafts = {
        d.sequence_index: d
        for d in await outreach_db.list_drafts(
            db, user_id=user_id, person_id=person_id, goal_id=goal_id
        )
        if d.channel == "email"
    }
    if drafts.get(sequence_index) is not None and drafts[sequence_index].sent_at:
        raise _ALREADY_SENT
    if sequence_index > 0 and not (
        drafts.get(sequence_index - 1) and drafts[sequence_index - 1].sent_at
    ):
        raise _PREVIOUS_NOT_SENT
    await outreach_db.upsert_drafts(
        db,
        user_id=user_id,
        person_id=person_id,
        drafts=[
            {"channel": "email", "sequence_index": sequence_index, "subject": subject, "body": body}
        ],
        goal_id=goal_id,
    )
    await db.commit()
    return await outreach_gmail.send_outreach_email(
        db, user_id=user_id, goal_id=goal_id, person_id=person_id, sequence_index=sequence_index
    )


def _decide(
    steps: list[OutreachDraft],
    person: Person,
    company: Company | None,
    sources: list[PersonSource],
    *,
    limit: int,
    mailbox: Mailbox,
    now: datetime,
) -> Decision | None:
    """The governor's answer from the person's sent emails, or None when none was sent."""
    sent = [d for d in steps if d.sent_at is not None]
    if not sent:
        return None
    last = max(sent, key=lambda d: d.sequence_index)
    assert last.sent_at is not None
    facts = build_facts(person, sources, company)
    return next_step(
        replied=(company is not None and company.stage in _ANSWERED)
        or person.stage == PersonStage.replied.value,
        closed=person.stage == PersonStage.closed.value or person.not_now_since is not None,
        bounced=person.outcome == PersonOutcomeValue.bounced.value,
        follow_ups_sent=sum(1 for d in sent if d.sequence_index > 0),
        last_sent_at=last.sent_at,
        strong_facts=sum(1 for f in facts if f.quotable and f.strength >= Strength.pointer),
        user_limit=limit,
        ceiling=settings.followups_max,
        mailbox=mailbox,
        now=now,
    )


async def follow_up_is_due(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, person_id: UUID, sequence_index: int
) -> bool:
    """Whether the governor, asked now, says follow-up number `sequence_index` is due. Unlike
    quiet_threads this counts only what was sent, so a follow-up already drafted still asks."""
    rows = await db.execute(
        select(OutreachDraft, Person, Company)
        .join(Person, and_(Person.id == OutreachDraft.person_id, Person.user_id == user_id))
        .outerjoin(Company, and_(Company.id == Person.company_id, Company.user_id == user_id))
        .where(
            OutreachDraft.user_id == user_id,
            OutreachDraft.goal_id == goal_id,
            OutreachDraft.person_id == person_id,
            OutreachDraft.channel == "email",
        )
    )
    found = rows.all()
    if not found:
        return False
    steps = [draft for draft, _, _ in found]
    person, company = found[0][1], found[0][2]
    now = datetime.now(UTC)
    limit = (await settings_service.get_settings(db, user_id=user_id)).max_sequence_index
    sources = await evidence_db.person_sources(db, user_id=user_id, person_id=person_id)
    decision = _decide(
        steps,
        person,
        company,
        sources,
        limit=limit,
        mailbox=await governor_service.mailbox_health(db, user_id=user_id, now=now),
        now=now,
    )
    sent = [d.sequence_index for d in steps if d.sent_at is not None]
    return (
        decision is not None and decision.action is Action.draft and max(sent) + 1 == sequence_index
    )


async def quiet_threads(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, quiet_for: timedelta
) -> list[QuietThread]:
    """People whose last sent email is older than `quiet_for` and for whom the
    governor says the next follow-up is due. Longest quiet first."""
    limit = (await settings_service.get_settings(db, user_id=user_id)).max_sequence_index
    rows = await db.execute(
        select(OutreachDraft, Person, Company)
        .join(Person, and_(Person.id == OutreachDraft.person_id, Person.user_id == user_id))
        .outerjoin(Company, and_(Company.id == Person.company_id, Company.user_id == user_id))
        .where(
            OutreachDraft.user_id == user_id,
            OutreachDraft.goal_id == goal_id,
            OutreachDraft.channel == "email",
        )
    )
    by_person: dict[UUID, list[tuple[OutreachDraft, Person, Company | None]]] = {}
    for draft, person, company in rows.all():
        by_person.setdefault(person.id, []).append((draft, person, company))
    now = datetime.now(UTC)
    mailbox = await governor_service.mailbox_health(db, user_id=user_id, now=now)
    sources = await evidence_db.sources_by_person(db, user_id=user_id, person_ids=list(by_person))
    found = []
    for steps in by_person.values():
        steps.sort(key=lambda s: s[0].sequence_index)
        last, person, company = steps[-1]
        if last.sent_at is None or now - last.sent_at < quiet_for:
            continue
        decision = _decide(
            [d for d, _, _ in steps],
            person,
            company,
            sources.get(person.id, []),
            limit=limit,
            mailbox=mailbox,
            now=now,
        )
        if decision is None or decision.action is not Action.draft:
            continue
        found.append(
            QuietThread(
                person_id=person.id,
                person_name=person.name,
                person_title=person.title,
                domain=company.domain if company else None,
                company_name=company.homepage_title if company else person.org_name,
                last_subject=last.subject or "",
                last_body=last.body,
                days_quiet=(now - last.sent_at).days,
                next_sequence=last.sequence_index + 1,
            )
        )
    return sorted(found, key=lambda t: -t.days_quiet)


@dataclass
class FreshContact:
    person_id: UUID
    person_name: str
    person_title: str | None
    domain: str | None
    company_name: str | None


async def fresh_contacts(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, limit: int
) -> list[FreshContact]:
    """Who a first message could go to today: the journey's own candidates when
    it names them, else the goal's chosen company contacts with an email and no
    message of any kind yet, best fit first."""
    goal = await goals_db.get_goal(db, user_id=user_id, goal_id=goal_id)
    path = get_journey(goal.journey).draft_candidates if goal else ""
    if path:
        ids = await load(path)(db, user_id=user_id, goal_id=goal_id, limit=limit)
        return await _people_contacts(db, user_id=user_id, person_ids=ids)
    written = select(OutreachDraft.person_id).where(
        OutreachDraft.user_id == user_id, OutreachDraft.goal_id == goal_id
    )
    rows = await db.execute(
        select(Person, Company)
        .join(Company, and_(Company.primary_contact_id == Person.id, Company.user_id == user_id))
        .where(
            Person.user_id == user_id,
            Company.goal_id == goal_id,
            Person.email.is_not(None),
            Person.stage != PersonStage.closed.value,
            Person.not_now_since.is_(None),
            Company.stage == CompanyStage.researched.value,
            Person.id.not_in(written),
        )
        .order_by(Company.fit_score.desc().nulls_last(), Company.domain)
        .limit(limit)
    )
    return [
        FreshContact(
            person_id=person.id,
            person_name=person.name,
            person_title=person.title,
            domain=company.domain,
            company_name=company.homepage_title,
        )
        for person, company in rows.all()
    ]


async def _people_contacts(
    db: AsyncSession, *, user_id: UUID, person_ids: list[UUID]
) -> list[FreshContact]:
    rows = await db.scalars(
        select(Person).where(Person.user_id == user_id, Person.id.in_(person_ids))
    )
    people = {p.id: p for p in rows}
    return [
        FreshContact(
            person_id=person.id,
            person_name=person.name,
            person_title=person.title,
            domain=None,
            company_name=person.org_name,
        )
        for person in (people[i] for i in person_ids if i in people)
    ]
