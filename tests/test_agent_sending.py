"""Sending what the person approved, and finding the sent messages that went
quiet so agents can ask whether to follow up. Every send goes through the one
Gmail send path; nothing here sends without an approved text."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, update

from app.core.errors import AppError
from app.db import outreach as outreach_db
from app.goals import service as goals_service
from app.goals.schemas import GoalCreate
from app.models.company import Company
from app.models.outreach_draft import OutreachDraft
from app.models.person import Person
from app.pipelines.meet_people.models.meet_people import PersonSource
from app.schemas.company import CompanyStage
from app.services import agent_sending
from app.services.connectors.gmail_api import GmailSend
from tests.goal_helpers import goal_id_for
from tests.test_contacts import _owner
from tests.test_today import _company


async def _contact(db, owner, domain: str, stage: CompanyStage | None = None):
    company_id = await _company(db, owner, domain, stage)
    person_id = await db.scalar(select(Company.primary_contact_id).where(Company.id == company_id))
    await db.execute(
        update(Person)
        .where(Person.id == person_id)
        .values(email=f"ceo@{domain}", email_status="verified")
    )
    return person_id


async def _give_material(db, owner, domain: str) -> None:
    """Two things worth saying, so a follow-up has something new to say."""
    await db.execute(
        update(Company)
        .where(Company.user_id == owner, Company.domain == domain)
        .values(
            profile_json={
                "why_reach_out_now": "Closed a Series A.",
                "biggest_challenge": "Scaling launch cadence.",
            }
        )
    )


async def _sent(db, owner, goal_id, person_id, sequence: int, days_ago: int) -> None:
    await outreach_db.upsert_drafts(
        db,
        user_id=owner,
        person_id=person_id,
        drafts=[{"channel": "email", "sequence_index": sequence, "subject": "s", "body": "b"}],
        goal_id=goal_id,
    )
    await db.execute(
        update(OutreachDraft)
        .where(OutreachDraft.person_id == person_id, OutreachDraft.sequence_index == sequence)
        .values(sent_at=datetime.now(UTC) - timedelta(days=days_ago))
    )


def _capture(monkeypatch) -> list[dict]:
    sends: list[dict] = []

    async def send(db, *, user_id, goal_id, person_id, sequence_index=0):
        rows = await outreach_db.list_drafts(
            db, user_id=user_id, person_id=person_id, goal_id=goal_id
        )
        draft = next(d for d in rows if d.sequence_index == sequence_index)
        sends.append({"seq": sequence_index, "subject": draft.subject, "body": draft.body})
        return GmailSend(message_id="m1", thread_id="t1")

    monkeypatch.setattr(agent_sending.outreach_gmail, "send_outreach_email", send)
    return sends


async def test_the_approved_text_is_what_gets_sent(db_session, monkeypatch):
    sends = _capture(monkeypatch)
    owner = await _owner(db_session, "send@agents.test")
    goal_id = await goal_id_for(db_session, owner)
    person_id = await _contact(db_session, owner, "send.com")

    sent = await agent_sending.send_approved(
        db_session,
        user_id=owner,
        goal_id=goal_id,
        person_id=person_id,
        sequence_index=0,
        subject="Hello",
        body="Approved words",
    )

    assert sent.message_id == "m1"
    assert sends == [{"seq": 0, "subject": "Hello", "body": "Approved words"}]


async def test_no_follow_up_before_the_first_message_and_no_second_send(db_session, monkeypatch):
    _capture(monkeypatch)
    owner = await _owner(db_session, "order@agents.test")
    goal_id = await goal_id_for(db_session, owner)
    person_id = await _contact(db_session, owner, "order.com")

    with pytest.raises(AppError) as early:
        await agent_sending.send_approved(
            db_session,
            user_id=owner,
            goal_id=goal_id,
            person_id=person_id,
            sequence_index=1,
            subject="Again",
            body="Following up",
        )
    assert early.value.code == "previous_message_not_sent"

    await _sent(db_session, owner, goal_id, person_id, 0, days_ago=1)
    with pytest.raises(AppError) as twice:
        await agent_sending.send_approved(
            db_session,
            user_id=owner,
            goal_id=goal_id,
            person_id=person_id,
            sequence_index=0,
            subject="Hi",
            body="Again",
        )
    assert twice.value.code == "outreach_already_sent"


async def test_quiet_threads_are_sent_messages_the_governor_says_are_due(db_session):
    owner = await _owner(db_session, "quiet@agents.test")
    goal_id = await goal_id_for(db_session, owner)
    quiet = await _contact(db_session, owner, "quiet.com")
    recent = await _contact(db_session, owner, "recent.com")
    replied = await _contact(db_session, owner, "replied.com", CompanyStage.responded)
    drafted = await _contact(db_session, owner, "drafted.com")
    await _give_material(db_session, owner, "quiet.com")
    for person_id in (quiet, replied, drafted):
        await _sent(db_session, owner, goal_id, person_id, 0, days_ago=8)
    await _sent(db_session, owner, goal_id, recent, 0, days_ago=2)
    await outreach_db.upsert_drafts(
        db_session,
        user_id=owner,
        person_id=drafted,
        drafts=[{"channel": "email", "sequence_index": 1, "subject": "s", "body": "b"}],
        goal_id=goal_id,
    )

    threads = await agent_sending.quiet_threads(
        db_session, user_id=owner, goal_id=goal_id, quiet_for=timedelta(days=7)
    )

    assert [(t.domain, t.next_sequence) for t in threads] == [("quiet.com", 1)]
    assert threads[0].last_body == "b" and threads[0].days_quiet == 8


async def test_fresh_contacts_have_an_email_and_no_message_yet(db_session):
    owner = await _owner(db_session, "fresh@agents.test")
    goal_id = await goal_id_for(db_session, owner)
    fresh = await _contact(db_session, owner, "fresh.com")
    written = await _contact(db_session, owner, "written.com")
    no_email = await _contact(db_session, owner, "noemail.com")
    await db_session.execute(update(Person).where(Person.id == no_email).values(email=None))
    await _sent(db_session, owner, goal_id, written, 0, days_ago=1)

    found = await agent_sending.fresh_contacts(db_session, user_id=owner, goal_id=goal_id, limit=5)

    assert [(c.person_id, c.domain) for c in found] == [(fresh, "fresh.com")]


async def test_quiet_threads_include_a_person_with_no_company(db_session):
    owner = await _owner(db_session, "quiet-meet@agents.test")
    goal = await goals_service.create_goal(
        db_session,
        user_id=owner,
        body=GoalCreate(journey="meet_people", title="Meet PMs", intent={"who": "PMs"}),
    )
    person = Person(
        user_id=owner,
        goal_id=goal.id,
        name="Ana Meet",
        role_category="other",
        source="meet_people",
        dedup_key="ana-meet",
        email="ana@meet.example",
        email_status="verified",
        org_name="Meet Co",
    )
    db_session.add(person)
    await db_session.flush()
    for n, quote in enumerate(("Ana spoke at PyCon on queues.", "Ana wrote about retries.")):
        db_session.add(
            PersonSource(
                user_id=owner,
                person_id=person.id,
                kind="event" if n == 0 else "article",
                url=f"https://meet.example/{n}",
                quote=quote,
            )
        )
    await _sent(db_session, owner, goal.id, person.id, 0, days_ago=8)

    [thread] = await agent_sending.quiet_threads(
        db_session, user_id=owner, goal_id=goal.id, quiet_for=timedelta(days=7)
    )

    assert (thread.person_name, thread.company_name, thread.domain) == ("Ana Meet", "Meet Co", None)


async def test_fresh_contacts_for_a_meet_goal_are_its_scored_people(db_session):
    owner = await _owner(db_session, "fresh-meet@agents.test")
    goal = await goals_service.create_goal(
        db_session,
        user_id=owner,
        body=GoalCreate(journey="meet_people", title="Meet PMs", intent={"who": "PMs"}),
    )
    scored = Person(
        user_id=owner,
        goal_id=goal.id,
        name="Sam Meet",
        role_category="other",
        source="meet_people",
        dedup_key="sam-meet",
        email="sam@meet.example",
        fit_score=80,
        org_name="Meet Co",
    )
    db_session.add(scored)
    await db_session.flush()

    [contact] = await agent_sending.fresh_contacts(
        db_session, user_id=owner, goal_id=goal.id, limit=5
    )

    assert (contact.person_id, contact.person_name, contact.domain) == (scored.id, "Sam Meet", None)
