"""Approving a batch: each draft goes through the one schedule call, the sends
are spread out, and a refused person does not stop the rest."""

from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from app.core.settings import settings
from app.db import outreach as outreach_db
from app.models.do_not_contact import DoNotContact
from app.models.outreach_draft import OutreachDraft
from app.services import outreach_batch
from tests.goal_helpers import goal_id_for
from tests.test_agent_sending import _contact
from tests.test_contacts import _owner
from tests.test_outreach_scheduling import _drafted, mail  # noqa: F401


def test_slots_are_at_least_the_send_gap_apart_and_vary():
    start = datetime(2026, 12, 22, 9, tzinfo=UTC)
    slots = outreach_batch.spread(start, 6, rng=random.Random(1))

    assert slots[0] == start
    gaps = [(b - a).total_seconds() for a, b in zip(slots, slots[1:], strict=False)]
    assert all(g >= settings.send_min_gap_seconds + 180 for g in gaps)
    assert len(set(gaps)) > 1


async def test_a_batch_schedules_each_draft_in_order(db_session, mail):
    owner = await _owner(db_session, "batch@outreach.test")
    goal_id, first = await _drafted(db_session, owner, "first.com")
    _, second = await _drafted(db_session, owner, "second.com")

    result = await outreach_batch.approve_batch(
        db_session,
        user_id=owner,
        goal_id=goal_id,
        person_ids=[first, second, first],
        sequence_index=0,
        start_at=None,
        rng=random.Random(1),
    )

    assert [s.person_id for s in result.scheduled] == [first, second]
    assert result.skipped == []
    assert result.scheduled[1].send_at - result.scheduled[0].send_at >= timedelta(
        seconds=settings.send_min_gap_seconds
    )
    stored = (await db_session.scalars(select(OutreachDraft.scheduled_for))).all()
    assert all(at is not None for at in stored)


async def test_a_refused_person_is_reported_and_the_rest_still_go(db_session, mail):
    owner = await _owner(db_session, "skip@outreach.test")
    goal_id, good = await _drafted(db_session, owner, "good.com")
    no_draft = await _contact(db_session, owner, "nodraft.com")
    _, blocked = await _drafted(db_session, owner, "blocked.com")
    db_session.add(DoNotContact(user_id=owner, kind="domain", value="blocked.com"))
    await db_session.flush()

    result = await outreach_batch.approve_batch(
        db_session,
        user_id=owner,
        goal_id=goal_id,
        person_ids=[no_draft, good, blocked],
        sequence_index=0,
        start_at=None,
        rng=random.Random(1),
    )

    assert [s.person_id for s in result.scheduled] == [good]
    assert {s.person_id: s.code for s in result.skipped} == {
        no_draft: "outreach_draft_not_found",
        blocked: "recipient_do_not_contact",
    }
    draft = await outreach_db.list_drafts(
        db_session, user_id=owner, person_id=good, goal_id=goal_id
    )
    assert draft[0].scheduled_for is not None


async def test_someone_elses_person_is_skipped_not_scheduled(db_session):
    owner = await _owner(db_session, "mine@outreach.test")
    other = await _owner(db_session, "theirs@outreach.test")
    goal_id = await goal_id_for(db_session, owner)
    _, theirs = await _drafted(db_session, other, "theirs.com")

    result = await outreach_batch.approve_batch(
        db_session,
        user_id=owner,
        goal_id=goal_id,
        person_ids=[theirs],
        sequence_index=0,
        start_at=None,
    )

    assert result.scheduled == [] and result.skipped[0].code == "person_not_found"
    left = await outreach_db.list_drafts(
        db_session, user_id=other, person_id=theirs, goal_id=await goal_id_for(db_session, other)
    )
    assert left[0].scheduled_for is None
