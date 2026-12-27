"""Someone set to not now is not drafted, sent, scheduled, reminded or picked
for a first message. Everyone else is as before."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select

from app.core.errors import AppError
from app.models.outreach_draft import OutreachDraft
from app.outreach_governor.rules import Action, Decision
from app.pipelines.meet_people.db import meet_people as meet_db
from app.schemas.outreach import DraftedOutreach, OutreachChannel, OutreachDraftEdit
from app.services import agent_reach_out, agent_sending, outreach_gmail, outreach_scheduling
from app.services import outreach as outreach_service
from tests.meet_people.test_conversations import (  # noqa: F401 - fixture
    _setup,
    _shown,
    api,  # noqa: F811
)
from tests.test_outreach_gmail import _connect_gmail

pytestmark = pytest.mark.asyncio

DRAFTED = DraftedOutreach(email_subject="Hi", email_body="Body", linkedin_message="Note")


async def _refused(call) -> str:
    with pytest.raises(AppError) as caught:
        await call
    return caught.value.code


async def test_nothing_is_written_sent_or_scheduled_while_set(db_session, api):  # noqa: F811
    user_id, goal, person, at, base = await _setup(db_session, api, "meet-pause@example.com")
    ids = {"user_id": user_id, "goal_id": goal.id, "person_id": person.id}
    later = datetime.now(UTC) + timedelta(days=1)
    await _connect_gmail(db_session, user_id)
    await outreach_service.save_message(db_session, **ids, sequence_index=0, drafted=DRAFTED)
    await outreach_scheduling.schedule(db_session, **ids, sequence_index=0, send_at=later)

    paused = (await api.put(f"{at}/not-now", json={"ask_again_on": "2027-06-01"})).json()
    again = (await api.put(f"{at}/not-now", json={})).json()

    codes = [
        await _refused(outreach_service.start_outreach_draft_run(db_session, **ids)),
        await _refused(outreach_service.writing_context(db_session, **ids)),
        await _refused(
            outreach_service.save_message(db_session, **ids, sequence_index=0, drafted=DRAFTED)
        ),
        await _refused(
            outreach_service.save_draft_edit(
                db_session,
                **ids,
                channel=OutreachChannel.email,
                edit=OutreachDraftEdit(body="New"),
            )
        ),
        await _refused(outreach_gmail.send_outreach_email(db_session, **ids)),
        await _refused(outreach_gmail.create_gmail_draft(db_session, **ids)),
        await _refused(
            outreach_scheduling.schedule(db_session, **ids, sequence_index=0, send_at=later)
        ),
        await _refused(agent_reach_out.save_draft(db_session, **ids, subject="a", body="b")),
        await _refused(
            agent_sending.send_approved(db_session, **ids, sequence_index=0, subject="a", body="b")
        ),
    ]
    reply = await api.post(f"{at}/reply", json={"their_message": "Hello"})
    waiting = await db_session.scalar(
        select(func.count())
        .select_from(OutreachDraft)
        .where(OutreachDraft.scheduled_for.is_not(None))
    )

    assert set(codes) == {"person_not_now"}
    assert reply.json()["error"]["code"] == "person_not_now"
    assert waiting == 0
    assert paused["not_now"]["ask_again_on"] == "2027-06-01"
    assert again["not_now"] == {"since": paused["not_now"]["since"], "ask_again_on": None}

    resumed = (await api.delete(f"{at}/not-now")).json()
    assert resumed["not_now"] is None and (await _shown(api, base))["not_now"] is None
    await outreach_service.save_message(db_session, **ids, sequence_index=0, drafted=DRAFTED)


async def test_they_are_not_picked_for_a_message_or_a_follow_up(  # noqa: F811
    db_session,
    api,  # noqa: F811
    monkeypatch,  # noqa: F811
):
    user_id, goal, person, at, _ = await _setup(db_session, api, "meet-pick@example.com")
    who = {"user_id": user_id, "goal_id": goal.id}
    assert await meet_db.draft_candidates(db_session, **who, limit=5) == [person.id]
    await api.put(f"{at}/not-now", json={})
    assert await meet_db.draft_candidates(db_session, **who, limit=5) == []
    assert await agent_sending.fresh_contacts(db_session, **who, limit=5) == []

    db_session.add(
        OutreachDraft(
            **who,
            person_id=person.id,
            channel="email",
            body="Hello",
            sent_at=datetime.now(UTC) - timedelta(days=30),
        )
    )
    await db_session.flush()
    closed: list[bool] = []

    def governor(**facts):
        closed.append(facts["closed"])
        return Decision(Action.stop, "closed")

    # The governor already stops on "closed"; not now reaches it the same way.
    monkeypatch.setattr(agent_sending, "next_step", governor)
    quiet = {"quiet_for": timedelta(days=1)}
    await agent_sending.quiet_threads(db_session, **who, **quiet)
    await api.delete(f"{at}/not-now")
    await agent_sending.quiet_threads(db_session, **who, **quiet)

    assert closed == [True, False]
