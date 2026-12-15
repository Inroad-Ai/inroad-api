"""Sending later: a draft scheduled for a time goes out then through the one
send path, unless it was edited, redrafted or cancelled in between."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.core.errors import AppError
from app.db import outreach as outreach_db
from app.models.outreach_draft import OutreachDraft
from app.schemas.outreach import OutreachChannel, OutreachDraftEdit
from app.services import outreach as outreach_service
from app.services import outreach_scheduling
from tests.career_arc_builders import FakeRedis
from tests.goal_helpers import goal_id_for
from tests.test_agent_sending import _contact
from tests.test_contacts import _owner


async def _drafted(db, owner, domain):
    goal_id = await goal_id_for(db, owner)
    person_id = await _contact(db, owner, domain)
    await outreach_db.upsert_drafts(
        db,
        user_id=owner,
        person_id=person_id,
        drafts=[{"channel": "email", "sequence_index": 0, "subject": "Hi", "body": "b"}],
        goal_id=goal_id,
    )
    return goal_id, person_id


@pytest.fixture
def queue(monkeypatch) -> FakeRedis:
    fake = FakeRedis()
    monkeypatch.setattr(outreach_scheduling, "get_arq_pool", lambda: fake)

    async def token(db, *, user_id, provider):
        return "token"

    monkeypatch.setattr(
        outreach_scheduling.outreach_gmail.connections_service,
        "get_valid_oauth_access_token",
        token,
    )
    return fake


async def _scheduled_for(db, person_id):
    return await db.scalar(
        select(OutreachDraft.scheduled_for).where(
            OutreachDraft.person_id == person_id, OutreachDraft.channel == "email"
        )
    )


async def test_scheduling_queues_the_send_for_that_time_and_editing_cancels_it(db_session, queue):
    owner = await _owner(db_session, "later@schedule.test")
    goal_id, person_id = await _drafted(db_session, owner, "later.com")
    when = datetime.now(UTC) + timedelta(hours=3)

    await outreach_scheduling.schedule(
        db_session,
        user_id=owner,
        goal_id=goal_id,
        person_id=person_id,
        sequence_index=0,
        send_at=when,
    )

    assert await _scheduled_for(db_session, person_id) == when
    assert queue.enqueued[0][0] == outreach_scheduling.JOB
    await outreach_service.save_draft_edit(
        db_session,
        user_id=owner,
        goal_id=goal_id,
        person_id=person_id,
        channel=OutreachChannel.email,
        edit=OutreachDraftEdit(body="changed"),
    )
    assert await _scheduled_for(db_session, person_id) is None


async def test_a_time_in_the_past_or_too_far_ahead_is_refused(db_session, queue):
    owner = await _owner(db_session, "bad@schedule.test")
    goal_id, person_id = await _drafted(db_session, owner, "bad.com")
    for when in (datetime.now(UTC) - timedelta(minutes=5), datetime.now(UTC) + timedelta(days=40)):
        with pytest.raises(AppError) as refused:
            await outreach_scheduling.schedule(
                db_session,
                user_id=owner,
                goal_id=goal_id,
                person_id=person_id,
                sequence_index=0,
                send_at=when,
            )
        assert refused.value.code == "schedule_time_invalid"


async def test_the_due_job_sends_only_what_is_still_scheduled_for_that_time(
    db_session, queue, monkeypatch
):
    sent: list[int] = []

    async def send(db, *, user_id, goal_id, person_id, sequence_index=0):
        sent.append(sequence_index)

    monkeypatch.setattr(outreach_scheduling.outreach_gmail, "send_outreach_email", send)
    owner = await _owner(db_session, "due@schedule.test")
    goal_id, person_id = await _drafted(db_session, owner, "due.com")
    when = datetime.now(UTC) + timedelta(hours=1)
    await outreach_scheduling.schedule(
        db_session,
        user_id=owner,
        goal_id=goal_id,
        person_id=person_id,
        sequence_index=0,
        send_at=when,
    )

    stale = when - timedelta(minutes=30)  # an earlier schedule that was replaced
    assert not await outreach_scheduling.send_due(
        db_session,
        user_id=owner,
        goal_id=goal_id,
        person_id=person_id,
        sequence_index=0,
        planned=stale,
    )
    assert await outreach_scheduling.send_due(
        db_session,
        user_id=owner,
        goal_id=goal_id,
        person_id=person_id,
        sequence_index=0,
        planned=when,
    )
    assert sent == [0] and await _scheduled_for(db_session, person_id) is None

    await outreach_scheduling.cancel(
        db_session, user_id=owner, goal_id=goal_id, person_id=person_id, sequence_index=0
    )
    assert not await outreach_scheduling.send_due(
        db_session,
        user_id=owner,
        goal_id=goal_id,
        person_id=person_id,
        sequence_index=0,
        planned=when,
    )


async def test_schedule_and_cancel_are_routes_on_a_persons_outreach():
    import httpx

    from app.main import app

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        paths = (await client.get("/openapi.json")).json()["paths"]
    route = paths["/api/people/{person_id}/outreach/send/{sequence_index}/schedule"]
    assert {"post", "delete"} <= route.keys()
