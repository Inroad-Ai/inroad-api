"""Learning from edits: a real rewrite is kept, a typo fix is not, only the
latest few stay, and they reach the next draft as style, never as facts."""

from __future__ import annotations

from app.db import outreach as outreach_db
from app.outreach_learning import db as learning_db
from app.outreach_learning import service as learning
from app.schemas.outreach import OutreachChannel, OutreachDraftEdit
from app.services import outreach as outreach_service
from tests.goal_helpers import goal_id_for
from tests.test_agent_sending import _contact
from tests.test_contacts import _owner
from tests.test_outreach_scheduling import _drafted

LONG = "I saw your talk on queue design and wanted to ask how you decide what to drop. " * 3
REWRITE = "Your queue talk stuck with me. What do you leave out, and why? Short call sometime?"


async def test_a_real_rewrite_is_kept_and_a_small_fix_is_not(db_session):
    owner = await _owner(db_session, "learn@edit.test")
    person = await _contact(db_session, owner, "learn.com")

    await learning.record_edit(
        db_session, user_id=owner, person_id=person, sequence_index=0, before=LONG, after=LONG + "!"
    )
    assert await learning_db.recent_edits(db_session, user_id=owner, limit=5) == []

    await learning.record_edit(
        db_session, user_id=owner, person_id=person, sequence_index=0, before=LONG, after=REWRITE
    )
    [kept] = await learning_db.recent_edits(db_session, user_id=owner, limit=5)
    assert kept.after == REWRITE


async def test_only_the_latest_edits_are_kept(db_session):
    owner = await _owner(db_session, "trim@edit.test")
    person = await _contact(db_session, owner, "trim.com")
    for i in range(learning_db.KEEP_PER_USER + 5):
        await learning.record_edit(
            db_session,
            user_id=owner,
            person_id=person,
            sequence_index=0,
            before=LONG,
            after=f"Version {i}: {REWRITE}",
        )

    kept = await learning_db.recent_edits(db_session, user_id=owner, limit=100)

    assert len(kept) == learning_db.KEEP_PER_USER
    assert kept[0].after.startswith(f"Version {learning_db.KEEP_PER_USER + 4}:")


async def test_the_style_section_shows_pairs_and_forbids_reusing_facts(db_session):
    owner = await _owner(db_session, "style@edit.test")
    person = await _contact(db_session, owner, "style.com")
    assert await learning.style_section(db_session, user_id=owner) == ""

    await learning.record_edit(
        db_session, user_id=owner, person_id=person, sequence_index=0, before=LONG, after=REWRITE
    )
    section = await learning.style_section(db_session, user_id=owner)

    assert "They wrote: " + REWRITE in section and "Never reuse a fact" in section


async def test_edits_belong_to_their_owner(db_session):
    mine = await _owner(db_session, "mine@edit.test")
    other = await _owner(db_session, "other@edit.test")
    person = await _contact(db_session, other, "other.com")
    await learning.record_edit(
        db_session, user_id=other, person_id=person, sequence_index=0, before=LONG, after=REWRITE
    )

    assert await learning.style_section(db_session, user_id=mine) == ""


async def test_saving_an_edit_records_it(db_session):
    owner = await _owner(db_session, "save@edit.test")
    goal_id, person = await _drafted(db_session, owner, "save.com")
    await outreach_db.update_draft(
        db_session,
        user_id=owner,
        goal_id=goal_id,
        person_id=person,
        channel="email",
        sequence_index=0,
        values={"body": LONG},
    )

    await outreach_service.save_draft_edit(
        db_session,
        user_id=owner,
        goal_id=await goal_id_for(db_session, owner),
        person_id=person,
        channel=OutreachChannel.email,
        edit=OutreachDraftEdit(body=REWRITE),
    )

    [kept] = await learning_db.recent_edits(db_session, user_id=owner, limit=5)
    assert (kept.before[:20], kept.after) == (LONG[:20], REWRITE)
