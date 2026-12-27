"""When a person was found, written to and answered: stored dates only."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app.models.outreach_draft import OutreachDraft
from app.schemas.people import PersonStage
from app.services import people_records
from tests.meet_people.test_conversations import _setup, _shown, api  # noqa: F401 - fixture

pytestmark = pytest.mark.asyncio


async def test_only_stored_dates_are_shown(db_session, api):  # noqa: F811 - the fixture
    user_id, goal, person, _, base = await _setup(db_session, api, "meet-dates@example.com")
    ids = {"user_id": user_id, "goal_id": goal.id, "person_id": person.id}

    before = await _shown(api, base)
    sent = datetime(2026, 12, 1, 9, tzinfo=UTC)
    db_session.add(OutreachDraft(**ids, channel="email", body="Hello", sent_at=sent))
    await db_session.flush()
    emailed = await _shown(api, base)
    await people_records.update_person_stage(db_session, **ids, new_stage=PersonStage.replied)
    answered = await _shown(api, base)
    await people_records.update_person_stage(db_session, **ids, new_stage=PersonStage.found)
    moved_back = await _shown(api, base)

    assert before["found_at"] and before["contacted_at"] is None and before["answered_at"] is None
    assert emailed["contacted_at"] == "2026-12-01T09:00:00Z" and emailed["answered_at"] is None
    assert answered["answered_at"]
    assert moved_back["answered_at"] is None
