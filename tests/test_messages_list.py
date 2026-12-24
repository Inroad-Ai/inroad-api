"""The Messages list: every email of the goal, whether drafted, scheduled,
sent or answered, grouped by person. Other people's emails never show."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import update

from app.db import outreach as outreach_db
from app.models.outreach_draft import OutreachDraft
from app.models.person import Person
from app.services import messages as messages_service
from tests.goal_helpers import goal_id_for
from tests.test_contacts import _owner
from tests.test_review_queue import _draft


async def _person_of(db, owner, domain: str):
    from app.services import today

    goal_id = await goal_id_for(db, owner)
    queue = await today.queue(db, user_id=owner, goal_id=goal_id)
    return next(i for i in queue.items if i.domain == domain).contact.person_id


async def test_each_state_shows_under_its_person(db_session):
    owner = await _owner(db_session, "messages@list.test")
    other = await _owner(db_session, "messages-other@list.test")
    await _draft(db_session, owner, "drafted.com", "Only a draft")
    await _draft(db_session, owner, "sent.com", "Went out", sent=True)
    await _draft(db_session, owner, "later.com", "Goes later")
    await _draft(db_session, other, "theirs.com", "Not yours")
    later = await _person_of(db_session, owner, "later.com")
    when = datetime.now(UTC) + timedelta(days=1)
    await db_session.execute(
        update(OutreachDraft)
        .where(OutreachDraft.person_id == later)
        .values(scheduled_for=when, gmail_thread_id="t-1")
    )

    result = await messages_service.message_list(
        db_session, user_id=owner, goal_id=await goal_id_for(db_session, owner)
    )

    by_subject = {t.emails[0].subject: t for t in result.items}
    assert set(by_subject) == {"Only a draft", "Went out", "Goes later"}
    assert by_subject["Went out"].emails[0].sent_at is not None
    assert by_subject["Goes later"].emails[0].scheduled_for == when
    assert by_subject["Only a draft"].emails[0].scheduled_for is None
    assert result.sent_last_24h == 1
    assert result.scheduled == 1


async def test_a_reply_and_a_bounce_show_on_the_thread(db_session):
    owner = await _owner(db_session, "messages-state@list.test")
    await _draft(db_session, owner, "replied.com", "They answered", sent=True)
    await _draft(db_session, owner, "bounced.com", "It bounced", sent=True)
    replied = await _person_of(db_session, owner, "replied.com")
    bounced = await _person_of(db_session, owner, "bounced.com")
    await db_session.execute(update(Person).where(Person.id == replied).values(stage="replied"))
    await db_session.execute(update(Person).where(Person.id == bounced).values(outcome="bounced"))

    result = await messages_service.message_list(
        db_session, user_id=owner, goal_id=await goal_id_for(db_session, owner)
    )

    by_id = {t.person_id: t for t in result.items}
    assert by_id[replied].stage == "replied"
    assert by_id[bounced].outcome == "bounced"


async def test_follow_ups_sit_in_order_under_one_person(db_session):
    owner = await _owner(db_session, "messages-order@list.test")
    await _draft(db_session, owner, "steps.com", "First", sent=True)
    person = await _person_of(db_session, owner, "steps.com")
    goal_id = await goal_id_for(db_session, owner)
    await outreach_db.upsert_drafts(
        db_session,
        user_id=owner,
        goal_id=goal_id,
        person_id=person,
        drafts=[{"channel": "email", "sequence_index": 1, "subject": "Second", "body": "Hi again"}],
    )

    result = await messages_service.message_list(db_session, user_id=owner, goal_id=goal_id)

    (thread,) = result.items
    assert [e.subject for e in thread.emails] == ["First", "Second"]


async def test_messages_route_needs_a_session():
    import httpx

    from app.main import app

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        assert (await client.get("/api/messages")).status_code == 401
        paths = (await client.get("/openapi.json")).json()["paths"]
    assert {"/api/messages", "/api/goals/{goal_id}/job-seeker/messages"} <= paths.keys()
