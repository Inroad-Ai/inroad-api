"""Outreach drafting: what reaches the model, what gets persisted, and the
failure paths - a company with nothing researched, a model returning a
blank field, and another user's person id. Against the real Postgres test
database (see conftest.py's db_session fixture), with the provider mocked
at the BaseLLMProvider boundary, same as test_synthesis.py.
"""

from __future__ import annotations

import uuid

import pytest
from pydantic import BaseModel, ValidationError

from app.core.errors import AppError
from app.core.llm.base import BaseLLMProvider, LLMInvalidResponseError, SchemaT
from app.db import outreach as outreach_db
from app.db import people as people_db
from app.models.company import Company
from app.schemas.dossier import Person, PersonRole
from app.schemas.outreach import DraftedOutreach, OutreachChannel, OutreachDraftEdit
from app.schemas.people import PersonStage
from app.schemas.profile import ProfileUpsert, WorkPreferenceOption
from app.schemas.resume import ProjectEntry, WorkHistoryEntry
from app.schemas.settings import FollowUpCadence
from app.services import outreach as outreach_service
from app.services import people_records as people_records_service
from app.services import pipeline_runs as pipeline_runs_service
from app.services import profile as profile_service
from app.services import settings as settings_service
from tests.helpers import make_user

DRAFTED = DraftedOutreach(
    email_subject="Your Series A and the platform role",
    email_body="Hi Jane,\n\nSaw the raise.\n\nAda",
    linkedin_message="Saw the raise - I have shipped the same ingest problem twice.",
)

PROFILE_JSON = {
    "what_it_does": "Builds reusable rockets.",
    "biggest_challenge": "Scaling launch cadence after the raise.",
    "tech_stack": ["Python", "Postgres"],
    "why_reach_out_now": "Closed a 12M Series A and is hiring platform engineers.",
}


class FakeProvider(BaseLLMProvider):
    def __init__(self, result: BaseModel | Exception) -> None:
        self._result = result
        self.prompts: list[str] = []

    async def generate_structured(self, prompt: str, schema: type[SchemaT]) -> SchemaT:
        self.prompts.append(prompt)
        if isinstance(self._result, Exception):
            raise self._result
        return self._result


async def _make_company(db_session, user_id, domain="acme.com", **overrides):
    fields = {
        "homepage_title": "Acme",
        "profile_json": PROFILE_JSON,
        "sample_roles": ["Platform Engineer"],
    }
    fields.update(overrides)
    company = Company(user_id=user_id, domain=domain, **fields)
    db_session.add(company)
    await db_session.flush()
    return company


async def _make_person(db_session, user_id, company_id, **overrides):
    fields = {
        "name": "Jane Doe",
        "role_category": PersonRole.founder,
        "title": "CEO",
        "source": "team-page",
    }
    fields.update(overrides)
    rows = await people_db.upsert_people(
        db_session, user_id=user_id, company_id=company_id, people=[Person(**fields)]
    )
    return rows[0]


async def _make_profile(db_session, user_id):
    return await profile_service.save_profile(
        db_session,
        user_id=user_id,
        data=ProfileUpsert(
            first_name="Ada",
            last_name="Lovelace",
            email="ada@example.com",
            phone="+1 555 0100",
            work_preference=[WorkPreferenceOption.remote],
            target_roles=["Platform Engineer"],
            summary="Backend engineer, data-heavy systems.",
            skills=["Python", "Postgres", "Kafka"],
            work_history=[
                WorkHistoryEntry(
                    company="Globex",
                    title="Senior Backend Engineer",
                    start_date="2021",
                    end_date="2025",
                    description="Rebuilt the ingest pipeline.",
                )
            ],
            projects=[ProjectEntry(name="pgqueue", description="A small job queue on Postgres.")],
        ),
    )


async def _setup(db_session, email="drafter@outreach.test", **company_overrides):
    user_id = await make_user(db_session, email)
    company = await _make_company(db_session, user_id, **company_overrides)
    person = await _make_person(db_session, user_id, company.id)
    await _make_profile(db_session, user_id)
    return user_id, person


# --------------------------------------------------------------------------
# drafting
# --------------------------------------------------------------------------


async def test_drafting_persists_one_row_per_channel(db_session):
    user_id, person = await _setup(db_session)
    provider = FakeProvider(DRAFTED)

    drafts = await outreach_service.draft_outreach(
        db_session, user_id=user_id, person_id=person.id, provider=provider
    )

    by_channel = {draft.channel: draft for draft in drafts}
    assert set(by_channel) == {OutreachChannel.email.value, OutreachChannel.linkedin.value}
    assert by_channel["email"].subject == DRAFTED.email_subject
    assert by_channel["email"].body == DRAFTED.email_body
    # A DM has no subject line, so the row carries none rather than a copy
    # of the email's.
    assert by_channel["linkedin"].subject is None
    assert by_channel["linkedin"].body == DRAFTED.linkedin_message


async def test_prompt_carries_company_person_and_sender_context(db_session):
    user_id, person = await _setup(db_session, email="prompt@outreach.test")
    provider = FakeProvider(DRAFTED)

    await outreach_service.draft_outreach(
        db_session, user_id=user_id, person_id=person.id, provider=provider
    )

    prompt = provider.prompts[0]
    assert "Closed a 12M Series A" in prompt
    assert "Jane Doe" in prompt
    assert "Platform Engineer" in prompt
    assert "Rebuilt the ingest pipeline" in prompt
    assert "pgqueue" in prompt


async def test_redrafting_replaces_the_existing_drafts(db_session):
    user_id, person = await _setup(db_session, email="redraft@outreach.test")

    await outreach_service.draft_outreach(
        db_session, user_id=user_id, person_id=person.id, provider=FakeProvider(DRAFTED)
    )
    second = DRAFTED.model_copy(update={"email_subject": "A different angle"})
    await outreach_service.draft_outreach(
        db_session, user_id=user_id, person_id=person.id, provider=FakeProvider(second)
    )

    drafts = await outreach_db.list_drafts(db_session, user_id=user_id, person_id=person.id)
    assert len(drafts) == 2
    assert next(d for d in drafts if d.channel == "email").subject == "A different angle"


# --------------------------------------------------------------------------
# failure paths
# --------------------------------------------------------------------------


async def test_company_with_nothing_researched_is_refused(db_session):
    user_id, person = await _setup(
        db_session,
        email="thin@outreach.test",
        profile_json=None,
        homepage_title=None,
        sample_roles=[],
    )
    provider = FakeProvider(DRAFTED)

    with pytest.raises(AppError) as exc_info:
        await outreach_service.draft_outreach(
            db_session, user_id=user_id, person_id=person.id, provider=provider
        )

    assert exc_info.value.code == "company_context_missing"
    assert provider.prompts == []


async def test_blank_field_from_the_model_is_rejected(db_session):
    user_id, person = await _setup(db_session, email="blank@outreach.test")
    blank = DRAFTED.model_copy(update={"linkedin_message": "   "})

    with pytest.raises(LLMInvalidResponseError):
        await outreach_service.draft_outreach(
            db_session, user_id=user_id, person_id=person.id, provider=FakeProvider(blank)
        )

    assert await outreach_db.list_drafts(db_session, user_id=user_id, person_id=person.id) == []


async def test_drafting_without_a_profile_is_refused(db_session):
    user_id = await make_user(db_session, "noprofile@outreach.test")
    company = await _make_company(db_session, user_id)
    person = await _make_person(db_session, user_id, company.id)

    with pytest.raises(AppError) as exc_info:
        await outreach_service.draft_outreach(
            db_session, user_id=user_id, person_id=person.id, provider=FakeProvider(DRAFTED)
        )

    assert exc_info.value.code == "profile_not_found"


async def test_another_users_person_is_not_draftable(db_session):
    _, person = await _setup(db_session, email="owner@outreach.test")
    stranger = await make_user(db_session, "stranger@outreach.test")

    with pytest.raises(AppError) as exc_info:
        await outreach_service.draft_outreach(
            db_session, user_id=stranger, person_id=person.id, provider=FakeProvider(DRAFTED)
        )

    assert exc_info.value.code == "person_not_found"


async def test_closed_contact_cannot_draft_outreach(db_session):
    user_id, person = await _setup(db_session, email="closed-draft@outreach.test")
    await people_records_service.update_person_stage(
        db_session, user_id=user_id, person_id=person.id, new_stage=PersonStage.closed
    )
    provider = FakeProvider(DRAFTED)

    with pytest.raises(AppError) as exc_info:
        await outreach_service.draft_outreach(
            db_session, user_id=user_id, person_id=person.id, provider=provider
        )

    assert exc_info.value.code == "outreach_closed"
    assert exc_info.value.status_code == 409
    assert provider.prompts == []


# --------------------------------------------------------------------------
# reading and editing
# --------------------------------------------------------------------------


async def test_drafts_are_scoped_to_their_owner(db_session):
    user_id, person = await _setup(db_session, email="scoped@outreach.test")
    await outreach_service.draft_outreach(
        db_session, user_id=user_id, person_id=person.id, provider=FakeProvider(DRAFTED)
    )
    stranger = await make_user(db_session, "scoped-stranger@outreach.test")

    mine = await outreach_service.list_drafts(db_session, user_id=user_id, person_id=person.id)
    assert len(mine) == 2
    with pytest.raises(AppError):
        await outreach_service.list_drafts(db_session, user_id=stranger, person_id=person.id)


async def test_saving_an_edit_keeps_it(db_session):
    user_id, person = await _setup(db_session, email="edit@outreach.test")
    await outreach_service.draft_outreach(
        db_session, user_id=user_id, person_id=person.id, provider=FakeProvider(DRAFTED)
    )

    saved = await outreach_service.save_draft_edit(
        db_session,
        user_id=user_id,
        person_id=person.id,
        channel=OutreachChannel.email,
        edit=OutreachDraftEdit(subject="My own subject", body="My own body."),
    )

    assert saved.subject == "My own subject"
    assert saved.body == "My own body."


async def test_editing_a_draft_that_was_never_generated_404s(db_session):
    user_id, person = await _setup(db_session, email="missing@outreach.test")

    with pytest.raises(AppError) as exc_info:
        await outreach_service.save_draft_edit(
            db_session,
            user_id=user_id,
            person_id=person.id,
            channel=OutreachChannel.linkedin,
            edit=OutreachDraftEdit(subject=None, body="Written before anything was drafted."),
        )

    assert exc_info.value.code == "outreach_draft_not_found"


async def test_editing_someone_elses_draft_404s(db_session):
    user_id, person = await _setup(db_session, email="editowner@outreach.test")
    await outreach_service.draft_outreach(
        db_session, user_id=user_id, person_id=person.id, provider=FakeProvider(DRAFTED)
    )
    stranger = await make_user(db_session, "editstranger@outreach.test")

    with pytest.raises(AppError):
        await outreach_service.save_draft_edit(
            db_session,
            user_id=stranger,
            person_id=person.id,
            channel=OutreachChannel.email,
            edit=OutreachDraftEdit(subject="Taken over", body="Not mine."),
        )

    drafts = await outreach_db.list_drafts(db_session, user_id=user_id, person_id=person.id)
    assert next(d for d in drafts if d.channel == "email").subject == DRAFTED.email_subject


async def test_closed_contact_cannot_edit_outreach(db_session):
    user_id, person = await _setup(db_session, email="closed-edit@outreach.test")
    await outreach_service.draft_outreach(
        db_session, user_id=user_id, person_id=person.id, provider=FakeProvider(DRAFTED)
    )
    await people_records_service.update_person_stage(
        db_session, user_id=user_id, person_id=person.id, new_stage=PersonStage.closed
    )

    with pytest.raises(AppError) as exc_info:
        await outreach_service.save_draft_edit(
            db_session,
            user_id=user_id,
            person_id=person.id,
            channel=OutreachChannel.email,
            edit=OutreachDraftEdit(subject="A different subject", body="A different body."),
        )

    assert exc_info.value.code == "outreach_closed"
    assert exc_info.value.status_code == 409


# --------------------------------------------------------------------------
# prompt building and the write boundary
# --------------------------------------------------------------------------


async def test_a_multi_line_subject_is_collapsed_before_it_is_stored(db_session):
    """A subject becomes an email header, and a linefeed in a header is
    rejected outright further down the line."""
    user_id, person = await _setup(db_session, email="subject@outreach.test")
    multiline = DRAFTED.model_copy(update={"email_subject": "Your Series A\nand the role"})

    drafts = await outreach_service.draft_outreach(
        db_session, user_id=user_id, person_id=person.id, provider=FakeProvider(multiline)
    )

    subject = next(d for d in drafts if d.channel == "email").subject
    assert subject == "Your Series A and the role"


async def test_a_project_with_no_name_does_not_reach_the_prompt_as_none(db_session):
    user_id = await make_user(db_session, "nameless@outreach.test")
    company = await _make_company(db_session, user_id)
    person = await _make_person(db_session, user_id, company.id)
    await profile_service.save_profile(
        db_session,
        user_id=user_id,
        data=ProfileUpsert(
            first_name="Ada",
            last_name="Lovelace",
            email="ada@example.com",
            phone="+1 555 0100",
            work_preference=[WorkPreferenceOption.remote],
            target_roles=["Platform Engineer"],
            projects=[ProjectEntry(name=None, description="A small job queue on Postgres.")],
        ),
    )
    provider = FakeProvider(DRAFTED)

    await outreach_service.draft_outreach(
        db_session, user_id=user_id, person_id=person.id, provider=provider
    )

    assert "None" not in provider.prompts[0]
    assert "A small job queue on Postgres." in provider.prompts[0]


async def test_an_upsert_cannot_overwrite_another_users_draft(db_session):
    """The unique index is on (person_id, channel), which says nothing about
    who owns the row, so the conflict arm carries the user_id filter too."""
    owner, person = await _setup(db_session, email="upsertowner@outreach.test")
    await outreach_service.draft_outreach(
        db_session, user_id=owner, person_id=person.id, provider=FakeProvider(DRAFTED)
    )
    stranger = await make_user(db_session, "upsertstranger@outreach.test")

    clobbered = await outreach_db.upsert_drafts(
        db_session,
        user_id=stranger,
        person_id=person.id,
        drafts=[{"channel": "email", "subject": "Taken over", "body": "Not yours."}],
    )

    assert clobbered == []
    drafts = await outreach_db.list_drafts(db_session, user_id=owner, person_id=person.id)
    assert next(d for d in drafts if d.channel == "email").subject == DRAFTED.email_subject


async def test_a_body_only_edit_leaves_the_subject_alone(db_session):
    """PATCH semantics: an omitted subject and an explicit null are
    different requests. Only the second clears the stored subject."""
    user_id, person = await _setup(db_session, email="bodyonly@outreach.test")
    await outreach_service.draft_outreach(
        db_session, user_id=user_id, person_id=person.id, provider=FakeProvider(DRAFTED)
    )

    saved = await outreach_service.save_draft_edit(
        db_session,
        user_id=user_id,
        person_id=person.id,
        channel=OutreachChannel.email,
        edit=OutreachDraftEdit.model_validate({"body": "Only the body changed."}),
    )

    assert saved.body == "Only the body changed."
    assert saved.subject == DRAFTED.email_subject


async def test_an_explicit_null_subject_does_clear_it(db_session):
    user_id, person = await _setup(db_session, email="nullsubject@outreach.test")
    await outreach_service.draft_outreach(
        db_session, user_id=user_id, person_id=person.id, provider=FakeProvider(DRAFTED)
    )

    saved = await outreach_service.save_draft_edit(
        db_session,
        user_id=user_id,
        person_id=person.id,
        channel=OutreachChannel.email,
        edit=OutreachDraftEdit.model_validate({"subject": None, "body": "No subject wanted."}),
    )

    assert saved.subject is None


def test_a_whitespace_only_body_is_rejected():
    """min_length alone lets "   " through, and a blank draft is an empty
    email with a real recipient on it."""
    with pytest.raises(ValidationError):
        OutreachDraftEdit.model_validate({"body": "   "})


# --------------------------------------------------------------------------
# follow-ups
# --------------------------------------------------------------------------


async def test_a_follow_up_persists_at_its_own_sequence_index(db_session):
    user_id, person = await _setup(db_session, email="followup@outreach.test")
    await outreach_service.draft_outreach(
        db_session, user_id=user_id, person_id=person.id, provider=FakeProvider(DRAFTED)
    )
    follow_up = DRAFTED.model_copy(update={"email_subject": "One more thing"})

    drafts = await outreach_service.draft_outreach(
        db_session,
        user_id=user_id,
        person_id=person.id,
        provider=FakeProvider(follow_up),
        sequence_index=1,
    )

    assert all(draft.sequence_index == 1 for draft in drafts)
    all_drafts = await outreach_db.list_drafts(db_session, user_id=user_id, person_id=person.id)
    assert len(all_drafts) == 4
    initial_email = next(d for d in all_drafts if d.channel == "email" and d.sequence_index == 0)
    assert initial_email.subject == DRAFTED.email_subject


async def test_a_follow_up_prompt_carries_the_prior_messages(db_session):
    user_id, person = await _setup(db_session, email="followupcontext@outreach.test")
    await outreach_service.draft_outreach(
        db_session, user_id=user_id, person_id=person.id, provider=FakeProvider(DRAFTED)
    )
    provider = FakeProvider(DRAFTED)

    await outreach_service.draft_outreach(
        db_session,
        user_id=user_id,
        person_id=person.id,
        provider=provider,
        sequence_index=1,
    )

    prompt = provider.prompts[0]
    assert "follow-up #1" in prompt.lower()
    assert DRAFTED.email_subject in prompt
    assert DRAFTED.email_body in prompt
    assert DRAFTED.linkedin_message in prompt


async def test_a_follow_up_beyond_the_cadence_limit_is_refused(db_session):
    user_id, person = await _setup(db_session, email="limit@outreach.test")
    await settings_service.update_settings(
        db_session, user_id=user_id, follow_up_cadence=FollowUpCadence.light
    )
    await outreach_service.draft_outreach(
        db_session, user_id=user_id, person_id=person.id, provider=FakeProvider(DRAFTED)
    )

    with pytest.raises(AppError) as exc_info:
        await outreach_service.draft_outreach(
            db_session,
            user_id=user_id,
            person_id=person.id,
            provider=FakeProvider(DRAFTED),
            sequence_index=4,  # light caps at 3 follow-ups
        )

    assert exc_info.value.code == "follow_up_limit_reached"


async def test_a_follow_up_cannot_skip_ahead_of_the_previous_one(db_session):
    user_id, person = await _setup(db_session, email="order@outreach.test")
    await outreach_service.draft_outreach(
        db_session, user_id=user_id, person_id=person.id, provider=FakeProvider(DRAFTED)
    )

    with pytest.raises(AppError) as exc_info:
        await outreach_service.draft_outreach(
            db_session,
            user_id=user_id,
            person_id=person.id,
            provider=FakeProvider(DRAFTED),
            sequence_index=2,  # follow-up 1 was never drafted
        )

    assert exc_info.value.code == "previous_follow_up_missing"


async def test_redrafting_a_follow_up_leaves_other_positions_alone(db_session):
    user_id, person = await _setup(db_session, email="followupredraft@outreach.test")
    await outreach_service.draft_outreach(
        db_session, user_id=user_id, person_id=person.id, provider=FakeProvider(DRAFTED)
    )
    await outreach_service.draft_outreach(
        db_session,
        user_id=user_id,
        person_id=person.id,
        provider=FakeProvider(DRAFTED),
        sequence_index=1,
    )
    second_follow_up = DRAFTED.model_copy(update={"email_subject": "A sharper angle"})

    await outreach_service.draft_outreach(
        db_session,
        user_id=user_id,
        person_id=person.id,
        provider=FakeProvider(second_follow_up),
        sequence_index=1,
    )

    all_drafts = await outreach_db.list_drafts(db_session, user_id=user_id, person_id=person.id)
    assert len(all_drafts) == 4
    follow_up_email = next(d for d in all_drafts if d.channel == "email" and d.sequence_index == 1)
    assert follow_up_email.subject == "A sharper angle"
    initial_email = next(d for d in all_drafts if d.channel == "email" and d.sequence_index == 0)
    assert initial_email.subject == DRAFTED.email_subject


async def test_a_subject_sent_for_the_linkedin_channel_is_ignored(db_session):
    user_id, person = await _setup(db_session, email="dmsubject@outreach.test")
    await outreach_service.draft_outreach(
        db_session, user_id=user_id, person_id=person.id, provider=FakeProvider(DRAFTED)
    )

    saved = await outreach_service.save_draft_edit(
        db_session,
        user_id=user_id,
        person_id=person.id,
        channel=OutreachChannel.linkedin,
        edit=OutreachDraftEdit(subject="DMs have no subject", body="Shorter version."),
    )

    assert saved.subject is None


# --------------------------------------------------------------------------
# enqueue and poll (the run moves the model call onto the worker)
# --------------------------------------------------------------------------


class FakePool:
    def __init__(self) -> None:
        self.enqueued: list[tuple[str, tuple]] = []

    async def enqueue_job(self, function: str, *args, _job_id: str) -> None:
        self.enqueued.append((function, args))


def _patch_pool(monkeypatch) -> FakePool:
    pool = FakePool()
    monkeypatch.setattr(pipeline_runs_service, "get_arq_pool", lambda: pool)
    return pool


async def test_start_run_creates_pending_run_and_enqueues(db_session, monkeypatch):
    pool = _patch_pool(monkeypatch)
    user_id, person = await _setup(db_session, email="startrun@outreach.test")

    run = await outreach_service.start_outreach_draft_run(
        db_session, user_id=user_id, person_id=person.id
    )

    assert run.status == "pending"
    assert run.kind == "outreach_draft"
    assert pool.enqueued == [("draft_outreach_job", (str(run.id), str(user_id), str(person.id), 0))]


async def test_start_run_rejects_a_closed_contact_before_enqueuing(db_session, monkeypatch):
    pool = _patch_pool(monkeypatch)
    user_id, person = await _setup(db_session, email="startclosed@outreach.test")
    await people_records_service.update_person_stage(
        db_session, user_id=user_id, person_id=person.id, new_stage=PersonStage.closed
    )

    with pytest.raises(AppError) as exc_info:
        await outreach_service.start_outreach_draft_run(
            db_session, user_id=user_id, person_id=person.id
        )

    assert exc_info.value.code == "outreach_closed"
    assert pool.enqueued == []


async def test_start_run_rejects_a_skipped_follow_up_before_enqueuing(db_session, monkeypatch):
    pool = _patch_pool(monkeypatch)
    user_id, person = await _setup(db_session, email="startskip@outreach.test")

    with pytest.raises(AppError) as exc_info:
        await outreach_service.start_outreach_draft_run(
            db_session, user_id=user_id, person_id=person.id, sequence_index=2
        )

    assert exc_info.value.code == "previous_follow_up_missing"
    assert pool.enqueued == []


async def test_get_run_404s_for_another_users_run(db_session, monkeypatch):
    _patch_pool(monkeypatch)
    user_id, person = await _setup(db_session, email="runowner@outreach.test")
    stranger = await make_user(db_session, "runstranger@outreach.test")
    run = await outreach_service.start_outreach_draft_run(
        db_session, user_id=user_id, person_id=person.id
    )

    with pytest.raises(AppError):
        await outreach_service.get_outreach_draft_run(
            db_session, user_id=stranger, person_id=person.id, run_id=run.id
        )
    with pytest.raises(AppError):
        await outreach_service.get_outreach_draft_run(
            db_session, user_id=user_id, person_id=person.id, run_id=uuid.uuid4()
        )


async def test_get_run_has_no_drafts_until_completed(db_session, monkeypatch):
    _patch_pool(monkeypatch)
    user_id, person = await _setup(db_session, email="runpending@outreach.test")
    run = await outreach_service.start_outreach_draft_run(
        db_session, user_id=user_id, person_id=person.id
    )

    result = await outreach_service.get_outreach_draft_run(
        db_session, user_id=user_id, person_id=person.id, run_id=run.id
    )

    assert result.status.value == "pending"
    assert result.drafts == []


async def test_get_run_returns_the_drafts_once_completed(db_session, monkeypatch):
    from app.db import pipeline_run as pipeline_run_db
    from app.db import pipeline_step as pipeline_step_db

    _patch_pool(monkeypatch)
    user_id, person = await _setup(db_session, email="runcomplete@outreach.test")
    run = await outreach_service.start_outreach_draft_run(
        db_session, user_id=user_id, person_id=person.id
    )
    # Stand in for the worker: draft, record the step, mark the run done.
    drafts = await outreach_service.draft_outreach(
        db_session, user_id=user_id, person_id=person.id, provider=FakeProvider(DRAFTED)
    )
    step = await pipeline_step_db.start_step(
        db_session, pipeline_run_id=run.id, step_name="draft_outreach"
    )
    await pipeline_step_db.finish_step(
        db_session,
        step_id=step.id,
        status="succeeded",
        output={"sequence_index": 0, "draft_ids": [str(draft.id) for draft in drafts]},
    )
    await pipeline_run_db.mark_finished(db_session, run_id=run.id, status="completed")

    result = await outreach_service.get_outreach_draft_run(
        db_session, user_id=user_id, person_id=person.id, run_id=run.id
    )

    assert result.status.value == "completed"
    assert {draft.channel for draft in result.drafts} == {
        OutreachChannel.email,
        OutreachChannel.linkedin,
    }


async def test_a_second_click_reuses_the_run_in_flight(db_session, monkeypatch):
    pool = _patch_pool(monkeypatch)
    user_id, person = await _setup(db_session, email="reuse@outreach.test")

    first = await outreach_service.start_outreach_draft_run(
        db_session, user_id=user_id, person_id=person.id
    )
    second = await outreach_service.start_outreach_draft_run(
        db_session, user_id=user_id, person_id=person.id
    )

    assert second.id == first.id
    assert len(pool.enqueued) == 1


async def test_drafts_for_different_people_run_side_by_side(db_session, monkeypatch):
    pool = _patch_pool(monkeypatch)
    user_id, person = await _setup(db_session, email="sidebyside@outreach.test")
    other = await _make_person(db_session, user_id, person.company_id, name="Sam Other")

    first = await outreach_service.start_outreach_draft_run(
        db_session, user_id=user_id, person_id=person.id
    )
    second = await outreach_service.start_outreach_draft_run(
        db_session, user_id=user_id, person_id=other.id
    )

    assert first.id != second.id
    assert len(pool.enqueued) == 2


async def test_polling_a_run_under_another_person_404s(db_session, monkeypatch):
    from app.db import pipeline_run as pipeline_run_db

    _patch_pool(monkeypatch)
    user_id, person = await _setup(db_session, email="wrongperson@outreach.test")
    other = await _make_person(db_session, user_id, person.company_id, name="Sam Other")
    run = await outreach_service.start_outreach_draft_run(
        db_session, user_id=user_id, person_id=person.id
    )
    match_run = await pipeline_run_db.create_pipeline_run(
        db_session, user_id=user_id, kind="company_match"
    )

    for run_id, person_id in ((run.id, other.id), (match_run.id, person.id)):
        with pytest.raises(AppError) as exc_info:
            await outreach_service.get_outreach_draft_run(
                db_session, user_id=user_id, person_id=person_id, run_id=run_id
            )
        assert exc_info.value.code == "outreach_draft_run_not_found"


async def test_active_runs_list_only_what_is_still_in_flight(db_session, monkeypatch):
    from app.db import pipeline_run as pipeline_run_db

    _patch_pool(monkeypatch)
    user_id, person = await _setup(db_session, email="active@outreach.test")
    run = await outreach_service.start_outreach_draft_run(
        db_session, user_id=user_id, person_id=person.id
    )

    [active] = await outreach_service.list_active_draft_runs(
        db_session, user_id=user_id, person_id=person.id
    )
    assert (active.id, active.sequence_index) == (run.id, 0)

    await pipeline_run_db.mark_finished(db_session, run_id=run.id, status="completed")
    assert (
        await outreach_service.list_active_draft_runs(
            db_session, user_id=user_id, person_id=person.id
        )
        == []
    )


async def test_a_queue_outage_fails_the_run_instead_of_leaving_it_pending(db_session, monkeypatch):
    from redis.exceptions import ConnectionError as RedisConnectionError

    from app.db import pipeline_run as pipeline_run_db

    class DownPool:
        async def enqueue_job(self, function: str, *args, _job_id: str) -> None:
            raise RedisConnectionError("redis is down")

    monkeypatch.setattr(pipeline_runs_service, "get_arq_pool", lambda: DownPool())
    user_id, person = await _setup(db_session, email="queuedown@outreach.test")

    with pytest.raises(AppError) as exc_info:
        await outreach_service.start_outreach_draft_run(
            db_session, user_id=user_id, person_id=person.id
        )

    assert (exc_info.value.code, exc_info.value.status_code) == ("queue_unavailable", 503)
    assert (
        await pipeline_run_db.find_active_run(db_session, user_id=user_id, kind="outreach_draft")
        is None
    )
