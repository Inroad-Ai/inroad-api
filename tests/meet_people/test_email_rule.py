"""No usable email, no message: meet people only, and before any model call."""

from __future__ import annotations

from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import func, select, update

from app.core.errors import AppError
from app.journeys.meet_people import service as meet_service
from app.models.outreach_draft import OutreachDraft
from app.models.person import Person
from app.models.pipeline_run import PipelineRun
from app.pipelines.meet_people.db import meet_people as meet_db
from app.schemas.outreach import DraftedOutreach
from app.services import agent_reach_out, agent_sending, people_records
from app.services import outreach as outreach_service
from app.services.connectors import enrichment
from tests.meet_people.test_outreach import ANSWER, _meet_person
from tests.test_outreach import FakeProvider

pytestmark = pytest.mark.asyncio

DRAFTED = DraftedOutreach(email_subject="Hi", email_body="Body", linkedin_message="Hello")


def connect(monkeypatch, *providers: str) -> None:
    async def resolve(db, *, user_id):
        return dict.fromkeys(providers, "key")

    monkeypatch.setattr(enrichment, "resolve_credentials", resolve)


async def _no_email(db_session, login: str, **changes):
    values = {"email": None, "email_status": None} | changes
    return await _meet_person(db_session, login, **values)


async def _refusal(call) -> str:
    with pytest.raises(AppError) as caught:
        await call
    assert caught.value.code == "person_has_no_email" and caught.value.status_code == 409
    return caught.value.message


@pytest.mark.parametrize(
    ("providers", "changes", "words"),
    [
        (
            (),
            {},
            "We found no public email for Andrew Gallant. Connect Apollo or Hunter and we can "
            "look there too. They do not have everyone.",
        ),
        (("hunter",), {}, "We can look in Hunter. It may not have Andrew Gallant."),
        (
            ("hunter",),
            {"email_checked_at": func.now()},
            "Hunter has no email for Andrew Gallant.",
        ),
        (
            ("apollo",),
            {"email": "a@example.org", "email_status": "bounced"},
            "We can look in Apollo. It may not have Andrew Gallant.",
        ),
    ],
)
async def test_drafting_is_refused_in_the_briefs_words(
    db_session, monkeypatch, providers, changes, words
):
    connect(monkeypatch, *providers)
    user_id, goal, person = await _no_email(db_session, "rule-words@example.com", **changes)
    provider = FakeProvider(ANSWER)

    message = await _refusal(
        outreach_service.draft_outreach(
            db_session, user_id=user_id, goal_id=goal.id, person_id=person.id, provider=provider
        )
    )

    assert message == words
    assert provider.prompts == []


async def test_no_run_is_queued_and_no_path_saves_a_message(db_session, monkeypatch):
    connect(monkeypatch)
    user_id, goal, person = await _no_email(db_session, "rule-paths@example.com")
    ids = {"user_id": user_id, "goal_id": goal.id, "person_id": person.id}
    runs = select(func.count()).select_from(PipelineRun).where(PipelineRun.kind == "outreach_draft")

    await _refusal(outreach_service.start_outreach_draft_run(db_session, **ids))
    await _refusal(outreach_service.writing_context(db_session, **ids))
    await _refusal(
        outreach_service.save_message(db_session, **ids, sequence_index=0, drafted=DRAFTED)
    )
    await _refusal(agent_reach_out.save_draft(db_session, **ids, subject="Hi", body="Body"))
    await _refusal(
        agent_sending.send_approved(db_session, **ids, sequence_index=0, subject="Hi", body="Body")
    )

    assert await db_session.scalar(runs) == 0
    assert await db_session.scalar(select(func.count()).select_from(OutreachDraft)) == 0


async def test_a_bounced_person_is_not_a_draft_candidate(db_session):
    user_id, goal, person = await _meet_person(db_session, "rule-candidates@example.com")
    ask = {"user_id": user_id, "goal_id": goal.id, "limit": 5}
    assert await meet_db.draft_candidates(db_session, **ask) == [person.id]

    await db_session.execute(
        update(Person).where(Person.id == person.id).values(email_status="bounced")
    )

    assert await meet_db.draft_candidates(db_session, **ask) == []


async def test_looking_and_finding_nothing_is_remembered(db_session, monkeypatch):
    user_id, goal, person = await _no_email(db_session, "rule-looked@example.com")
    ids = {"user_id": user_id, "goal_id": goal.id, "person_id": person.id}

    async def nothing(db, *, user_id, name, organization_name, domain):
        return None, None

    monkeypatch.setattr(people_records, "find_contact_info", nothing)
    connect(monkeypatch, "hunter")

    result = await people_records.enrich_person(db_session, **ids)

    assert not result.found and result.person.email_checked_at is not None
    body = await meet_service.get_goal_people(db_session, user_id=user_id, goal_id=goal.id)
    groups = [body.current, *body.earlier]
    [shown] = body.in_progress + [p for g in groups if g for p in g.people]
    assert shown.email_checked_at is not None
    message = await _refusal(outreach_service.start_outreach_draft_run(db_session, **ids))
    assert message == "Hunter has no email for Andrew Gallant."


async def test_other_journeys_are_not_checked(db_session):
    from app.services import outreach_meet

    async def goal(db, *, user_id, goal_id):
        return SimpleNamespace(journey="job_seeker")

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(outreach_meet.goals_db, "get_goal", goal)
        await outreach_meet.ensure_email(
            db_session,
            user_id=None,
            goal_id=None,
            person=Person(name="No Email", email=None),
        )


@pytest.mark.parametrize("status", [402, 429])
async def test_a_finder_with_no_credit_left_says_so(db_session, monkeypatch, status):
    user_id, goal, person = await _no_email(db_session, "rule-credit@example.com")

    async def broke(provider, credential, name, organization_name, domain):
        request = httpx.Request("GET", "https://api.hunter.io/v2/email-finder")
        raise httpx.HTTPStatusError(
            "no credit", request=request, response=httpx.Response(status, request=request)
        )

    async def spend(db, *, user_id):
        return None

    monkeypatch.setattr(enrichment, "_lookup", broke)
    monkeypatch.setattr(enrichment.enrichment_budget, "spend_lookup", spend)
    connect(monkeypatch, "hunter")

    with pytest.raises(AppError) as caught:
        await people_records.enrich_person(
            db_session, user_id=user_id, goal_id=goal.id, person_id=person.id
        )

    assert (caught.value.code, caught.value.status_code) == ("provider_out_of_credit", 409)
    assert caught.value.message == "Your Hunter account has no searches left."
