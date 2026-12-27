"""Writing to a person a meet people search found: no company, so the draft
is built from why they were picked and what their page says."""

from __future__ import annotations

import pytest
from sqlalchemy import update

from app.models.person import Person
from app.outreach_writer.schemas import WriterAnswer
from app.pipelines.meet_people.db import meet_people as meet_db
from app.pipelines.meet_people.schemas.meet import Candidate
from app.services import outreach as outreach_service
from tests.helpers import make_user
from tests.meet_people.fakes import meet_goal
from tests.test_outreach import FakeProvider, _make_profile

pytestmark = pytest.mark.asyncio

ANSWER = WriterAnswer(
    fact_id="source-0",
    noticed="He built ripgrep and keeps it fast.",
    ask="One question about what he leaves out.",
    subject="A question about ripgrep",
    message=(
        "I use ripgrep every day to search code, and I noticed it stays fast while "
        "other tools keep adding features. I am learning Rust and want to understand how "
        "a tool like that is kept simple. Could I ask you one question about how you "
        "decide what stays out?"
    ),
)


async def _meet_person(db_session, login: str, **changes):
    user_id = await make_user(db_session, login)
    await _make_profile(db_session, user_id)
    goal = await meet_goal(db_session, user_id, {"who": "Rust maintainers", "why": "To learn"})
    candidate = Candidate.model_validate(
        {
            "name": "Andrew Gallant",
            "title": None,
            "org": "openai",
            "place": "Marlborough, MA",
            "found_by": ["github"],
            "fit": 100,
            "why": "Maintains ripgrep, a Rust tool with 71k stars.",
            "fit_breakdown": [
                {
                    "criterion": "role",
                    "result": "match",
                    "evidence": "ripgrep maintainer",
                    "points": 67,
                }
            ],
            "sources": [
                {
                    "kind": "github",
                    "url": "https://github.com/BurntSushi",
                    "quote": "Repositories: ripgrep",
                    "seen_at": "2026-12-16T09:00:00Z",
                }
            ],
        }
    )
    await meet_db.save_run(
        db_session,
        user_id=user_id,
        goal_id=goal.id,
        run_id=await _run_id(db_session, user_id, goal.id),
        people=[candidate],
        plan=None,
        counts={},
        notes=[],
    )
    person = (await meet_db.goal_people(db_session, user_id=user_id, goal_id=goal.id))[0][0]
    # Meet people writes only to someone with an email.
    changes = {"email": "andrew@example.org", "email_status": "published"} | changes
    if changes:
        await db_session.execute(update(Person).where(Person.id == person.id).values(**changes))
        await db_session.refresh(person)
    return user_id, goal, person


async def _run_id(db_session, user_id, goal_id):
    from app.db import pipeline_run as pipeline_run_db

    run = await pipeline_run_db.create_pipeline_run(
        db_session, user_id=user_id, goal_id=goal_id, kind="meet_people_find"
    )
    return run.id


async def test_a_meet_person_is_written_to_from_their_page_and_the_senders_wish(db_session):
    user_id, goal, person = await _meet_person(db_session, "meet-draft@example.com")
    provider = FakeProvider(ANSWER)

    drafts = await outreach_service.draft_outreach(
        db_session, user_id=user_id, goal_id=goal.id, person_id=person.id, provider=provider
    )

    assert {d.channel for d in drafts} == {"email", "linkedin"}
    prompt = provider.prompts[0]
    assert "Maintains ripgrep" in prompt and "ripgrep maintainer" in prompt
    assert "Why they want to meet them: To learn" in prompt
    assert "github.com/BurntSushi" in prompt
    email = next(d for d in drafts if d.channel == "email")
    assert email.body.startswith("Hi Andrew,\n\n") and "ripgrep" in email.body


async def test_what_the_sender_asked_the_message_to_be_about_reaches_the_writer(db_session):
    user_id, goal, person = await _meet_person(db_session, "meet-angle@example.com")
    provider = FakeProvider(ANSWER)

    await outreach_service.draft_outreach(
        db_session,
        user_id=user_id,
        goal_id=goal.id,
        person_id=person.id,
        provider=provider,
        angle="how you decide what stays out of a tool",
    )

    assert "how you decide what stays out of a tool" in provider.prompts[0]


async def test_a_meet_person_with_nothing_known_is_refused(db_session):
    from sqlalchemy import delete

    from app.core.errors import AppError
    from app.pipelines.meet_people.models.meet_people import PersonSource

    user_id, goal, person = await _meet_person(
        db_session, "meet-empty@example.com", why=None, fit_breakdown=None
    )
    await db_session.execute(delete(PersonSource).where(PersonSource.person_id == person.id))

    with pytest.raises(AppError) as caught:
        await outreach_service.draft_outreach(
            db_session,
            user_id=user_id,
            goal_id=goal.id,
            person_id=person.id,
            provider=FakeProvider(ANSWER),
        )

    assert caught.value.code == "person_context_missing"


async def test_a_meet_persons_draft_shows_in_the_review_queue(db_session):
    user_id, goal, person = await _meet_person(db_session, "meet-review@example.com")
    await outreach_service.draft_outreach(
        db_session,
        user_id=user_id,
        goal_id=goal.id,
        person_id=person.id,
        provider=FakeProvider(ANSWER),
    )

    waiting = await outreach_service.waiting_for_review(
        db_session, user_id=user_id, goal_id=goal.id
    )

    assert [w.person_name for w in waiting] == ["Andrew Gallant"]
    assert waiting[0].company_id is None and waiting[0].company_domain is None


async def test_a_meet_person_can_be_looked_up_for_an_email(db_session, monkeypatch):
    from app.schemas.dossier import EmailStatus
    from app.services import people_records
    from app.services.connectors.contact_match import ContactMatch

    user_id, goal, person = await _meet_person(
        db_session, "meet-lookup@example.com", email=None, email_status=None
    )
    seen: dict = {}

    async def found(db, *, user_id, name, organization_name, domain):
        seen.update(name=name, organization_name=organization_name, domain=domain)
        match = ContactMatch(
            email="andrew@example.org", linkedin_url=None, email_status=EmailStatus.verified
        )
        return match, "hunter"

    monkeypatch.setattr(people_records, "find_contact_info", found)

    result = await people_records.enrich_person(
        db_session, user_id=user_id, goal_id=goal.id, person_id=person.id
    )

    assert result.found and result.person.email == "andrew@example.org"
    assert seen == {"name": "Andrew Gallant", "organization_name": "openai", "domain": None}
