from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from app.core.errors import AppError
from app.db import companies as companies_db
from app.db import outreach as outreach_db
from app.db import today_item_states as states_db
from app.schemas.company import CompanyStage
from app.schemas.dossier import (
    CompanyDossier,
    HiringResult,
    PeopleResult,
    Person,
    PersonRole,
    RolePosting,
)
from app.schemas.today import TodayKind
from app.services import companies as companies_service
from app.services import today
from tests.goal_helpers import goal_id_for
from tests.test_contacts import _owner

REMOTE = {"location": "Remote - Worldwide", "workplace_type": "remote"}


async def _company(db, owner, domain: str, stage: CompanyStage | None = None):
    founder = Person(
        name=f"Founder of {domain}", role_category=PersonRole.founder, title="CEO", source="s"
    )
    dossier = CompanyDossier(
        domain=domain,
        hiring=HiringResult(
            is_hiring=True,
            role_postings=[
                RolePosting(title="Backend Engineer", url=f"https://{domain}/1", **REMOTE)
            ],
        ),
        people=PeopleResult(people=[founder]),
    )
    company = await companies_service.save_research_result(
        db, user_id=owner, dossier=dossier, goal_id=await goal_id_for(db, owner)
    )
    company_id = company.id
    if stage is not None:
        await companies_service.update_stage(
            db,
            user_id=owner,
            company_id=company_id,
            new_stage=stage,
            goal_id=await goal_id_for(db, owner),
        )
    return company_id


async def _age_contact(db, owner, company_id, days: int) -> None:
    await companies_db.update_company(
        db,
        user_id=owner,
        company_id=company_id,
        values={"contacted_at": datetime.now(UTC) - timedelta(days=days)},
        goal_id=await goal_id_for(db, owner),
    )


async def test_the_queue_orders_replies_then_interviews_then_follow_ups_then_reach_outs(
    db_session,
):
    owner = await _owner(db_session, "queue@today.test")
    await _company(db_session, owner, "fresh.com")
    quiet = await _company(db_session, owner, "quiet.com", CompanyStage.contacted)
    await _age_contact(db_session, owner, quiet, 9)
    await _company(db_session, owner, "talk.com", CompanyStage.interviewing)
    await _company(db_session, owner, "replied.com", CompanyStage.responded)

    queue = await today.queue(
        db_session, user_id=owner, goal_id=await goal_id_for(db_session, owner)
    )

    assert [(item.kind, item.domain) for item in queue.items] == [
        (TodayKind.reply, "replied.com"),
        (TodayKind.interview, "talk.com"),
        (TodayKind.follow_up, "quiet.com"),
        (TodayKind.reach_out, "fresh.com"),
    ]
    follow_up = queue.items[2]
    assert follow_up.reason == "No reply in 9 days"
    assert follow_up.days_since_contact == 9
    assert follow_up.id == f"follow_up:{quiet}"
    assert follow_up.role is not None and follow_up.role.title == "Backend Engineer"
    assert follow_up.contact is not None


async def test_a_follow_up_waits_a_week_and_closed_companies_never_show(db_session):
    owner = await _owner(db_session, "week@today.test")
    recent = await _company(db_session, owner, "recent.com", CompanyStage.contacted)
    await _age_contact(db_session, owner, recent, 3)
    await _company(db_session, owner, "gone.com", CompanyStage.rejected)

    queue = await today.queue(
        db_session, user_id=owner, goal_id=await goal_id_for(db_session, owner)
    )

    assert queue.items == []


async def test_the_next_unsent_draft_rides_along_with_the_item(db_session):
    owner = await _owner(db_session, "draft@today.test")
    company_id = await _company(db_session, owner, "drafts.com", CompanyStage.responded)
    first = (
        await today.queue(db_session, user_id=owner, goal_id=await goal_id_for(db_session, owner))
    ).items[0]
    assert first.draft is None
    await outreach_db.upsert_drafts(
        db_session,
        user_id=owner,
        person_id=first.contact.person_id,
        drafts=[{"channel": "email", "sequence_index": 0, "subject": "Hi", "body": "Hello there"}],
        goal_id=await goal_id_for(db_session, owner),
    )

    item = (
        await today.queue(db_session, user_id=owner, goal_id=await goal_id_for(db_session, owner))
    ).items[0]

    assert item.company_id == company_id
    assert item.draft is not None and item.draft.body == "Hello there"


async def test_snoozing_hides_an_item_and_undo_brings_it_back(db_session):
    owner = await _owner(db_session, "snooze@today.test")
    company_id = await _company(db_session, owner, "later.com", CompanyStage.responded)

    await today.snooze(
        db_session,
        user_id=owner,
        company_id=company_id,
        kind=TodayKind.reply,
        days=2,
        goal_id=await goal_id_for(db_session, owner),
    )
    hidden = await today.queue(
        db_session, user_id=owner, goal_id=await goal_id_for(db_session, owner)
    )
    await today.undo(
        db_session,
        user_id=owner,
        company_id=company_id,
        kind=TodayKind.reply,
        goal_id=await goal_id_for(db_session, owner),
    )
    back = await today.queue(
        db_session, user_id=owner, goal_id=await goal_id_for(db_session, owner)
    )

    assert (hidden.items, hidden.snoozed) == ([], 1)
    assert [item.domain for item in back.items] == ["later.com"] and back.snoozed == 0


async def test_done_stays_done_until_the_stage_changes(db_session):
    owner = await _owner(db_session, "done@today.test")
    company_id = await _company(db_session, owner, "handled.com", CompanyStage.responded)

    await today.done(
        db_session,
        user_id=owner,
        company_id=company_id,
        kind=TodayKind.reply,
        goal_id=await goal_id_for(db_session, owner),
    )
    assert (
        await today.queue(db_session, user_id=owner, goal_id=await goal_id_for(db_session, owner))
    ).items == []

    await companies_service.update_stage(
        db_session,
        user_id=owner,
        company_id=company_id,
        new_stage=CompanyStage.interviewing,
        goal_id=await goal_id_for(db_session, owner),
    )
    after = await today.queue(
        db_session, user_id=owner, goal_id=await goal_id_for(db_session, owner)
    )
    assert [item.kind for item in after.items] == [TodayKind.interview]


async def test_a_done_follow_up_returns_when_a_newer_message_goes_quiet(db_session):
    owner = await _owner(db_session, "again@today.test")
    company_id = await _company(db_session, owner, "again.com", CompanyStage.contacted)
    await _age_contact(db_session, owner, company_id, 10)
    await today.done(
        db_session,
        user_id=owner,
        company_id=company_id,
        kind=TodayKind.follow_up,
        goal_id=await goal_id_for(db_session, owner),
    )
    assert (
        await today.queue(db_session, user_id=owner, goal_id=await goal_id_for(db_session, owner))
    ).items == []

    # Marked done 20 days ago, before the message that is now 10 days old.
    state = (
        await states_db.list_for_user(
            db_session, user_id=owner, goal_id=await goal_id_for(db_session, owner)
        )
    )[(company_id, TodayKind.follow_up.value)]
    state.done_at = datetime.now(UTC) - timedelta(days=20)
    await db_session.commit()

    assert [
        item.domain
        for item in (
            await today.queue(
                db_session, user_id=owner, goal_id=await goal_id_for(db_session, owner)
            )
        ).items
    ] == ["again.com"]


async def test_nobody_acts_on_another_users_company(db_session):
    owner = await _owner(db_session, "mine@today.test")
    stranger = await _owner(db_session, "theirs@today.test")
    company_id = await _company(db_session, owner, "private.com", CompanyStage.responded)

    with pytest.raises(AppError) as caught:
        await today.snooze(
            db_session,
            user_id=stranger,
            company_id=company_id,
            kind=TodayKind.reply,
            days=1,
            goal_id=await goal_id_for(db_session, stranger),
        )
    with pytest.raises(AppError):
        await today.done(
            db_session,
            user_id=stranger,
            company_id=uuid4(),
            kind=TodayKind.reply,
            goal_id=await goal_id_for(db_session, stranger),
        )

    assert caught.value.status_code == 404
    assert (
        await today.queue(
            db_session, user_id=stranger, goal_id=await goal_id_for(db_session, stranger)
        )
    ).items == []
