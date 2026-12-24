"""The Review queue: every unsent draft for the current goal, with who it is
for and at which company, newest first. Sent drafts and other people's
drafts never show."""

from __future__ import annotations

from app.db import outreach as outreach_db
from app.services import outreach as outreach_service
from app.services import today
from tests.goal_helpers import goal_id_for
from tests.test_contacts import _owner
from tests.test_today import _company


async def _draft(db, owner, domain: str, subject: str, sent: bool = False) -> None:
    goal_id = await goal_id_for(db, owner)
    await _company(db, owner, domain)
    queue = await today.queue(db, user_id=owner, goal_id=goal_id)
    person = next(i for i in queue.items if i.domain == domain).contact.person_id
    await outreach_db.upsert_drafts(
        db,
        user_id=owner,
        person_id=person,
        drafts=[{"channel": "email", "sequence_index": 0, "subject": subject, "body": "Hi"}],
        goal_id=goal_id,
    )
    if sent:
        await outreach_db.mark_sent(
            db, user_id=owner, person_id=person, channel="email", sequence_index=0, goal_id=goal_id
        )


async def test_review_lists_unsent_drafts_with_person_and_company(db_session):
    owner = await _owner(db_session, "review@queue.test")
    other = await _owner(db_session, "review-other@queue.test")
    await _draft(db_session, owner, "waiting.com", "Hello Waiting")
    await _draft(db_session, owner, "gone.com", "Already sent", sent=True)
    await _draft(db_session, other, "theirs.com", "Not yours")

    items = await outreach_service.waiting_for_review(
        db_session, user_id=owner, goal_id=await goal_id_for(db_session, owner)
    )

    assert [(i.company_domain, i.subject) for i in items] == [("waiting.com", "Hello Waiting")]
    assert items[0].person_name == "Founder of waiting.com" and items[0].sequence_index == 0


async def test_review_route_needs_a_session():
    import httpx

    from app.main import app

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        assert (await client.get("/api/review")).status_code == 401


async def test_review_is_mounted_for_the_default_and_each_goal():
    import httpx

    from app.main import app

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        paths = (await client.get("/openapi.json")).json()["paths"]
    assert {"/api/review", "/api/goals/{goal_id}/job-seeker/review"} <= paths.keys()


async def test_each_waiting_draft_says_how_much_can_be_said_to_its_person(db_session):
    owner = await _owner(db_session, "chips@queue.test")
    await _draft(db_session, owner, "chip.com", "Hello Chip")

    [item] = await outreach_service.waiting_for_review(
        db_session, user_id=owner, goal_id=await goal_id_for(db_session, owner)
    )

    assert item.evidence is not None
    assert item.evidence.status in ("ready", "thin", "needs_context")
