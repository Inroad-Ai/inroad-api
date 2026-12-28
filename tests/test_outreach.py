"""Outreach drafting: what reaches the model, what gets persisted, and the
failure paths - a company with nothing researched, a model returning a
blank field, and another user's person id. Against the real Postgres test
database (see conftest.py's db_session fixture), with the provider mocked
at the BaseLLMProvider boundary, same as test_synthesis.py.
"""

from __future__ import annotations

import contextlib
import uuid

import pytest
from pydantic import BaseModel, ValidationError

from app.core.errors import AppError
from app.core.llm.base import BaseLLMProvider, SchemaT
from app.db import outreach as outreach_db
from app.db import people as people_db
from app.goals import dispatch
from app.models.company import Company
from app.outreach_writer.schemas import WriterAnswer
from app.schemas.dossier import Person, PersonRole
from app.schemas.outreach import DraftedOutreach, OutreachChannel, OutreachDraftEdit
from app.schemas.people import PersonStage
from app.schemas.profile import ProfileUpsert, WorkPreferenceOption
from app.schemas.resume import ProjectEntry, WorkHistoryEntry
from app.schemas.settings import FollowUpCadence
from app.services import career_arc as career_arc_service
from app.services import outreach as outreach_service
from app.services import people_records as people_records_service
from app.services import pipeline_runs as pipeline_runs_service
from app.services import profile as profile_service
from app.services import settings as settings_service
from tests.career_arc_builders import document, role, story, strength
from tests.goal_helpers import goal_id_for
from tests.helpers import make_user

DRAFTED = DraftedOutreach(
    email_subject="Your Series A and the platform role",
    email_body="Hi Jane,\n\nSaw the raise.\n\nAda",
    linkedin_message="Saw the raise - I have shipped the same ingest problem twice.",
)

ANSWER = WriterAnswer(
    fact_id="company-now",
    noticed="They closed a round and are hiring platform engineers.",
    ask="A short call about how they handle launch cadence.",
    subject=DRAFTED.email_subject,
    message=(
        "I saw that you closed your Series A and are now hiring platform engineers. I have "
        "built ingest pipelines in Python and shipped the same ingest problem twice, so I know "
        "how launch cadence strains a platform after a raise. Could we have a short call so I "
        "can ask how your team is handling it?"
    ),
)

# A founder's message: no claims about a CV the writer is never given.
FOUNDER_ANSWER = ANSWER.model_copy(
    update={
        "message": (
            "You closed a Series A and are hiring platform engineers. I am building WAIVS, "
            "which handles the patient messages around surgery so staff do not chase them by "
            "hand. Is that a problem your clinic has, and would a short call be useful?"
        ),
    }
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
        self.instructions: list[str | None] = []

    async def generate_structured(
        self, prompt: str, schema: type[SchemaT], *, instructions: str | None = None
    ) -> SchemaT:
        self.prompts.append(prompt)
        self.instructions.append(instructions)
        if isinstance(self._result, Exception):
            raise self._result
        if schema is WriterAnswer and isinstance(self._result, DraftedOutreach):
            return ANSWER.model_copy(update={"subject": self._result.email_subject})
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
        db_session,
        user_id=user_id,
        company_id=company_id,
        people=[Person(**fields)],
        goal_id=await goal_id_for(db_session, user_id),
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
        db_session,
        user_id=user_id,
        person_id=person.id,
        provider=provider,
        goal_id=await goal_id_for(db_session, user_id),
    )

    by_channel = {draft.channel: draft for draft in drafts}
    assert set(by_channel) == {OutreachChannel.email.value, OutreachChannel.linkedin.value}
    assert by_channel["email"].subject == DRAFTED.email_subject
    # Both channels are rendered from one message, and the opt-out line is
    # added to the email.
    assert by_channel["email"].body.startswith("Hi Jane,\n\n" + ANSWER.message)
    assert by_channel["email"].body.endswith(outreach_service.OPT_OUT_LINE)
    # A DM has no subject line, so the row carries none rather than a copy
    # of the email's.
    assert by_channel["linkedin"].subject is None
    assert by_channel["linkedin"].body == f"Hi Jane, {ANSWER.message}"


async def test_prompt_carries_company_person_and_sender_context(db_session):
    user_id, person = await _setup(db_session, email="prompt@outreach.test")
    provider = FakeProvider(DRAFTED)

    await outreach_service.draft_outreach(
        db_session,
        user_id=user_id,
        person_id=person.id,
        provider=provider,
        goal_id=await goal_id_for(db_session, user_id),
    )

    prompt = provider.prompts[0]
    assert "Closed a 12M Series A" in prompt
    assert "Jane Doe" in prompt
    assert "Platform Engineer" in prompt
    assert "Rebuilt the ingest pipeline" in prompt
    assert "pgqueue" in prompt


async def _draft_for_job(db_session, email: str, answers: list[str], **kwargs):
    user_id, person = await _setup(
        db_session,
        email=email,
        matched_role_title="Staff Data Engineer (Remote)",
        matched_role_url="https://jobs.example.test/acme/1",
    )
    provider = FakeProvider(DRAFTED)
    scripted = [ANSWER.model_copy(update={"message": text}) for text in answers]

    async def answer(prompt, schema, *, instructions=None):
        provider.prompts.append(prompt)
        return scripted.pop(0)

    provider.generate_structured = answer
    drafts = await outreach_service.draft_outreach(
        db_session,
        user_id=user_id,
        person_id=person.id,
        provider=provider,
        goal_id=await goal_id_for(db_session, user_id),
        **kwargs,
    )
    return provider, next(d for d in drafts if d.channel == OutreachChannel.email.value)


NAMES_THE_JOB = ANSWER.message.replace("platform engineers", "a staff data engineer")


async def test_a_note_that_leaves_the_job_out_is_written_again(db_session):
    provider, email = await _draft_for_job(
        db_session, "job@outreach.test", [ANSWER.message, NAMES_THE_JOB]
    )

    assert "Staff Data Engineer (Remote)" in provider.prompts[0]
    assert "https://jobs.example.test/acme/1" in provider.prompts[0]
    assert "does not say which job" in provider.prompts[1]
    assert "staff data engineer" in email.body


async def test_a_note_about_what_the_sender_asked_for_may_leave_the_job_out(db_session):
    provider, _ = await _draft_for_job(
        db_session, "angle@outreach.test", [ANSWER.message], angle="their launch cadence"
    )

    assert len(provider.prompts) == 1


async def test_redrafting_replaces_the_existing_drafts(db_session):
    user_id, person = await _setup(db_session, email="redraft@outreach.test")

    await outreach_service.draft_outreach(
        db_session,
        user_id=user_id,
        person_id=person.id,
        provider=FakeProvider(DRAFTED),
        goal_id=await goal_id_for(db_session, user_id),
    )
    second = DRAFTED.model_copy(update={"email_subject": "A different angle"})
    await outreach_service.draft_outreach(
        db_session,
        user_id=user_id,
        person_id=person.id,
        provider=FakeProvider(second),
        goal_id=await goal_id_for(db_session, user_id),
    )

    drafts = await outreach_db.list_drafts(
        db_session,
        user_id=user_id,
        person_id=person.id,
        goal_id=await goal_id_for(db_session, user_id),
    )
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
            db_session,
            user_id=user_id,
            person_id=person.id,
            provider=provider,
            goal_id=await goal_id_for(db_session, user_id),
        )

    assert exc_info.value.code == "company_context_missing"
    assert provider.prompts == []


async def test_blank_field_from_the_model_is_rejected(db_session):
    user_id, person = await _setup(db_session, email="blank@outreach.test")
    blank = ANSWER.model_copy(update={"subject": "   "})

    with pytest.raises(AppError) as exc_info:
        await outreach_service.draft_outreach(
            db_session,
            user_id=user_id,
            person_id=person.id,
            provider=FakeProvider(blank),
            goal_id=await goal_id_for(db_session, user_id),
        )
    assert exc_info.value.code == "draft_not_usable"

    assert (
        await outreach_db.list_drafts(
            db_session,
            user_id=user_id,
            person_id=person.id,
            goal_id=await goal_id_for(db_session, user_id),
        )
        == []
    )


async def test_drafting_without_a_profile_is_refused(db_session):
    user_id = await make_user(db_session, "noprofile@outreach.test")
    company = await _make_company(db_session, user_id)
    person = await _make_person(db_session, user_id, company.id)

    with pytest.raises(AppError) as exc_info:
        await outreach_service.draft_outreach(
            db_session,
            user_id=user_id,
            person_id=person.id,
            provider=FakeProvider(DRAFTED),
            goal_id=await goal_id_for(db_session, user_id),
        )

    assert exc_info.value.code == "profile_not_found"


async def test_another_users_person_is_not_draftable(db_session):
    _, person = await _setup(db_session, email="owner@outreach.test")
    stranger = await make_user(db_session, "stranger@outreach.test")

    with pytest.raises(AppError) as exc_info:
        await outreach_service.draft_outreach(
            db_session,
            user_id=stranger,
            person_id=person.id,
            provider=FakeProvider(DRAFTED),
            goal_id=await goal_id_for(db_session, stranger),
        )

    assert exc_info.value.code == "person_not_found"


async def test_closed_contact_cannot_draft_outreach(db_session):
    user_id, person = await _setup(db_session, email="closed-draft@outreach.test")
    await people_records_service.update_person_stage(
        db_session,
        user_id=user_id,
        person_id=person.id,
        new_stage=PersonStage.closed,
        goal_id=await goal_id_for(db_session, user_id),
    )
    provider = FakeProvider(DRAFTED)

    with pytest.raises(AppError) as exc_info:
        await outreach_service.draft_outreach(
            db_session,
            user_id=user_id,
            person_id=person.id,
            provider=provider,
            goal_id=await goal_id_for(db_session, user_id),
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
        db_session,
        user_id=user_id,
        person_id=person.id,
        provider=FakeProvider(DRAFTED),
        goal_id=await goal_id_for(db_session, user_id),
    )
    stranger = await make_user(db_session, "scoped-stranger@outreach.test")

    mine = await outreach_service.list_drafts(
        db_session,
        user_id=user_id,
        person_id=person.id,
        goal_id=await goal_id_for(db_session, user_id),
    )
    assert len(mine) == 2
    with pytest.raises(AppError):
        await outreach_service.list_drafts(
            db_session,
            user_id=stranger,
            person_id=person.id,
            goal_id=await goal_id_for(db_session, stranger),
        )


async def test_saving_an_edit_keeps_it(db_session):
    user_id, person = await _setup(db_session, email="edit@outreach.test")
    await outreach_service.draft_outreach(
        db_session,
        user_id=user_id,
        person_id=person.id,
        provider=FakeProvider(DRAFTED),
        goal_id=await goal_id_for(db_session, user_id),
    )

    saved = await outreach_service.save_draft_edit(
        db_session,
        user_id=user_id,
        person_id=person.id,
        channel=OutreachChannel.email,
        edit=OutreachDraftEdit(subject="My own subject", body="My own body."),
        goal_id=await goal_id_for(db_session, user_id),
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
            goal_id=await goal_id_for(db_session, user_id),
        )

    assert exc_info.value.code == "outreach_draft_not_found"


async def test_editing_someone_elses_draft_404s(db_session):
    user_id, person = await _setup(db_session, email="editowner@outreach.test")
    await outreach_service.draft_outreach(
        db_session,
        user_id=user_id,
        person_id=person.id,
        provider=FakeProvider(DRAFTED),
        goal_id=await goal_id_for(db_session, user_id),
    )
    stranger = await make_user(db_session, "editstranger@outreach.test")

    with pytest.raises(AppError):
        await outreach_service.save_draft_edit(
            db_session,
            user_id=stranger,
            person_id=person.id,
            channel=OutreachChannel.email,
            edit=OutreachDraftEdit(subject="Taken over", body="Not mine."),
            goal_id=await goal_id_for(db_session, stranger),
        )

    drafts = await outreach_db.list_drafts(
        db_session,
        user_id=user_id,
        person_id=person.id,
        goal_id=await goal_id_for(db_session, user_id),
    )
    assert next(d for d in drafts if d.channel == "email").subject == DRAFTED.email_subject


async def test_closed_contact_cannot_edit_outreach(db_session):
    user_id, person = await _setup(db_session, email="closed-edit@outreach.test")
    await outreach_service.draft_outreach(
        db_session,
        user_id=user_id,
        person_id=person.id,
        provider=FakeProvider(DRAFTED),
        goal_id=await goal_id_for(db_session, user_id),
    )
    await people_records_service.update_person_stage(
        db_session,
        user_id=user_id,
        person_id=person.id,
        new_stage=PersonStage.closed,
        goal_id=await goal_id_for(db_session, user_id),
    )

    with pytest.raises(AppError) as exc_info:
        await outreach_service.save_draft_edit(
            db_session,
            user_id=user_id,
            person_id=person.id,
            channel=OutreachChannel.email,
            edit=OutreachDraftEdit(subject="A different subject", body="A different body."),
            goal_id=await goal_id_for(db_session, user_id),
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
        db_session,
        user_id=user_id,
        person_id=person.id,
        provider=FakeProvider(multiline),
        goal_id=await goal_id_for(db_session, user_id),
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
        db_session,
        user_id=user_id,
        person_id=person.id,
        provider=provider,
        goal_id=await goal_id_for(db_session, user_id),
    )

    assert "None" not in provider.prompts[0]
    assert "A small job queue on Postgres." in provider.prompts[0]


async def test_an_upsert_cannot_overwrite_another_users_draft(db_session):
    """The unique index is on (person_id, channel), which says nothing about
    who owns the row, so the conflict arm carries the user_id filter too."""
    owner, person = await _setup(db_session, email="upsertowner@outreach.test")
    await outreach_service.draft_outreach(
        db_session,
        user_id=owner,
        person_id=person.id,
        provider=FakeProvider(DRAFTED),
        goal_id=await goal_id_for(db_session, owner),
    )
    stranger = await make_user(db_session, "upsertstranger@outreach.test")

    clobbered = await outreach_db.upsert_drafts(
        db_session,
        user_id=stranger,
        person_id=person.id,
        drafts=[{"channel": "email", "subject": "Taken over", "body": "Not yours."}],
        goal_id=await goal_id_for(db_session, stranger),
    )

    assert clobbered == []
    drafts = await outreach_db.list_drafts(
        db_session, user_id=owner, person_id=person.id, goal_id=await goal_id_for(db_session, owner)
    )
    assert next(d for d in drafts if d.channel == "email").subject == DRAFTED.email_subject


async def test_a_body_only_edit_leaves_the_subject_alone(db_session):
    """PATCH semantics: an omitted subject and an explicit null are
    different requests. Only the second clears the stored subject."""
    user_id, person = await _setup(db_session, email="bodyonly@outreach.test")
    await outreach_service.draft_outreach(
        db_session,
        user_id=user_id,
        person_id=person.id,
        provider=FakeProvider(DRAFTED),
        goal_id=await goal_id_for(db_session, user_id),
    )

    saved = await outreach_service.save_draft_edit(
        db_session,
        user_id=user_id,
        person_id=person.id,
        channel=OutreachChannel.email,
        edit=OutreachDraftEdit.model_validate({"body": "Only the body changed."}),
        goal_id=await goal_id_for(db_session, user_id),
    )

    assert saved.body == "Only the body changed."
    assert saved.subject == DRAFTED.email_subject


async def test_an_explicit_null_subject_does_clear_it(db_session):
    user_id, person = await _setup(db_session, email="nullsubject@outreach.test")
    await outreach_service.draft_outreach(
        db_session,
        user_id=user_id,
        person_id=person.id,
        provider=FakeProvider(DRAFTED),
        goal_id=await goal_id_for(db_session, user_id),
    )

    saved = await outreach_service.save_draft_edit(
        db_session,
        user_id=user_id,
        person_id=person.id,
        channel=OutreachChannel.email,
        edit=OutreachDraftEdit.model_validate({"subject": None, "body": "No subject wanted."}),
        goal_id=await goal_id_for(db_session, user_id),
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
        db_session,
        user_id=user_id,
        person_id=person.id,
        provider=FakeProvider(DRAFTED),
        goal_id=await goal_id_for(db_session, user_id),
    )
    follow_up = DRAFTED.model_copy(update={"email_subject": "One more thing"})

    drafts = await outreach_service.draft_outreach(
        db_session,
        user_id=user_id,
        person_id=person.id,
        provider=FakeProvider(follow_up),
        sequence_index=1,
        goal_id=await goal_id_for(db_session, user_id),
    )

    assert all(draft.sequence_index == 1 for draft in drafts)
    all_drafts = await outreach_db.list_drafts(
        db_session,
        user_id=user_id,
        person_id=person.id,
        goal_id=await goal_id_for(db_session, user_id),
    )
    assert len(all_drafts) == 4
    initial_email = next(d for d in all_drafts if d.channel == "email" and d.sequence_index == 0)
    assert initial_email.subject == DRAFTED.email_subject


async def test_a_follow_up_prompt_carries_the_prior_messages(db_session):
    user_id, person = await _setup(db_session, email="followupcontext@outreach.test")
    await outreach_service.draft_outreach(
        db_session,
        user_id=user_id,
        person_id=person.id,
        provider=FakeProvider(DRAFTED),
        goal_id=await goal_id_for(db_session, user_id),
    )
    provider = FakeProvider(DRAFTED)

    await outreach_service.draft_outreach(
        db_session,
        user_id=user_id,
        person_id=person.id,
        provider=provider,
        sequence_index=1,
        goal_id=await goal_id_for(db_session, user_id),
    )

    prompt = provider.prompts[0]
    assert "follow-up #1" in provider.instructions[0].lower()
    assert DRAFTED.email_subject in prompt
    assert ANSWER.message in prompt


async def test_a_follow_up_beyond_the_cadence_limit_is_refused(db_session):
    user_id, person = await _setup(db_session, email="limit@outreach.test")
    await settings_service.update_settings(
        db_session, user_id=user_id, follow_up_cadence=FollowUpCadence.light
    )
    await outreach_service.draft_outreach(
        db_session,
        user_id=user_id,
        person_id=person.id,
        provider=FakeProvider(DRAFTED),
        goal_id=await goal_id_for(db_session, user_id),
    )

    with pytest.raises(AppError) as exc_info:
        await outreach_service.draft_outreach(
            db_session,
            user_id=user_id,
            person_id=person.id,
            provider=FakeProvider(DRAFTED),
            sequence_index=2,
            goal_id=await goal_id_for(db_session, user_id),  # light caps at 1 follow-up
        )

    assert exc_info.value.code == "follow_up_limit_reached"


async def test_a_follow_up_cannot_skip_ahead_of_the_previous_one(db_session):
    user_id, person = await _setup(db_session, email="order@outreach.test")
    await outreach_service.draft_outreach(
        db_session,
        user_id=user_id,
        person_id=person.id,
        provider=FakeProvider(DRAFTED),
        goal_id=await goal_id_for(db_session, user_id),
    )

    with pytest.raises(AppError) as exc_info:
        await outreach_service.draft_outreach(
            db_session,
            user_id=user_id,
            person_id=person.id,
            provider=FakeProvider(DRAFTED),
            sequence_index=2,
            goal_id=await goal_id_for(db_session, user_id),  # follow-up 1 was never drafted
        )

    assert exc_info.value.code == "previous_follow_up_missing"


async def test_redrafting_a_follow_up_leaves_other_positions_alone(db_session):
    user_id, person = await _setup(db_session, email="followupredraft@outreach.test")
    await outreach_service.draft_outreach(
        db_session,
        user_id=user_id,
        person_id=person.id,
        provider=FakeProvider(DRAFTED),
        goal_id=await goal_id_for(db_session, user_id),
    )
    await outreach_service.draft_outreach(
        db_session,
        user_id=user_id,
        person_id=person.id,
        provider=FakeProvider(DRAFTED),
        sequence_index=1,
        goal_id=await goal_id_for(db_session, user_id),
    )
    second_follow_up = DRAFTED.model_copy(update={"email_subject": "A sharper angle"})

    await outreach_service.draft_outreach(
        db_session,
        user_id=user_id,
        person_id=person.id,
        provider=FakeProvider(second_follow_up),
        sequence_index=1,
        goal_id=await goal_id_for(db_session, user_id),
    )

    all_drafts = await outreach_db.list_drafts(
        db_session,
        user_id=user_id,
        person_id=person.id,
        goal_id=await goal_id_for(db_session, user_id),
    )
    assert len(all_drafts) == 4
    follow_up_email = next(d for d in all_drafts if d.channel == "email" and d.sequence_index == 1)
    assert follow_up_email.subject == "A sharper angle"
    initial_email = next(d for d in all_drafts if d.channel == "email" and d.sequence_index == 0)
    assert initial_email.subject == DRAFTED.email_subject


async def test_a_subject_sent_for_the_linkedin_channel_is_ignored(db_session):
    user_id, person = await _setup(db_session, email="dmsubject@outreach.test")
    await outreach_service.draft_outreach(
        db_session,
        user_id=user_id,
        person_id=person.id,
        provider=FakeProvider(DRAFTED),
        goal_id=await goal_id_for(db_session, user_id),
    )

    saved = await outreach_service.save_draft_edit(
        db_session,
        user_id=user_id,
        person_id=person.id,
        channel=OutreachChannel.linkedin,
        edit=OutreachDraftEdit(subject="DMs have no subject", body="Shorter version."),
        goal_id=await goal_id_for(db_session, user_id),
    )

    assert saved.subject is None


# --------------------------------------------------------------------------
# enqueue and poll (the run moves the model call onto the worker)
# --------------------------------------------------------------------------


class FakePool:
    def __init__(self) -> None:
        self.enqueued: list[tuple[str, tuple]] = []

    async def enqueue_job(self, function: str, *args) -> None:
        self.enqueued.append((function, args))


def _patch_pool(monkeypatch) -> FakePool:
    pool = FakePool()
    monkeypatch.setattr(pipeline_runs_service, "get_arq_pool", lambda: pool)
    monkeypatch.setattr(dispatch, "get_arq_pool", lambda: pool)
    return pool


async def test_start_run_creates_pending_run_and_enqueues(db_session, monkeypatch):
    pool = _patch_pool(monkeypatch)
    user_id, person = await _setup(db_session, email="startrun@outreach.test")

    run = await outreach_service.start_outreach_draft_run(
        db_session,
        user_id=user_id,
        person_id=person.id,
        goal_id=await goal_id_for(db_session, user_id),
    )

    assert run.status == "pending"
    assert run.kind == "outreach_draft"
    assert pool.enqueued == [("draft_outreach_job", (str(run.id), str(user_id), str(run.goal_id)))]
    assert run.params == {"person_id": str(person.id), "sequence_index": 0}


async def test_start_run_rejects_a_closed_contact_before_enqueuing(db_session, monkeypatch):
    pool = _patch_pool(monkeypatch)
    user_id, person = await _setup(db_session, email="startclosed@outreach.test")
    await people_records_service.update_person_stage(
        db_session,
        user_id=user_id,
        person_id=person.id,
        new_stage=PersonStage.closed,
        goal_id=await goal_id_for(db_session, user_id),
    )

    with pytest.raises(AppError) as exc_info:
        await outreach_service.start_outreach_draft_run(
            db_session,
            user_id=user_id,
            person_id=person.id,
            goal_id=await goal_id_for(db_session, user_id),
        )

    assert exc_info.value.code == "outreach_closed"
    assert pool.enqueued == []


async def test_start_run_rejects_a_skipped_follow_up_before_enqueuing(db_session, monkeypatch):
    pool = _patch_pool(monkeypatch)
    user_id, person = await _setup(db_session, email="startskip@outreach.test")

    with pytest.raises(AppError) as exc_info:
        await outreach_service.start_outreach_draft_run(
            db_session,
            user_id=user_id,
            person_id=person.id,
            sequence_index=2,
            goal_id=await goal_id_for(db_session, user_id),
        )

    assert exc_info.value.code == "previous_follow_up_missing"
    assert pool.enqueued == []


async def test_get_run_404s_for_another_users_run(db_session, monkeypatch):
    _patch_pool(monkeypatch)
    user_id, person = await _setup(db_session, email="runowner@outreach.test")
    stranger = await make_user(db_session, "runstranger@outreach.test")
    run = await outreach_service.start_outreach_draft_run(
        db_session,
        user_id=user_id,
        person_id=person.id,
        goal_id=await goal_id_for(db_session, user_id),
    )

    with pytest.raises(AppError):
        await outreach_service.get_outreach_draft_run(
            db_session,
            user_id=stranger,
            person_id=person.id,
            run_id=run.id,
            goal_id=await goal_id_for(db_session, stranger),
        )
    with pytest.raises(AppError):
        await outreach_service.get_outreach_draft_run(
            db_session,
            user_id=user_id,
            person_id=person.id,
            run_id=uuid.uuid4(),
            goal_id=await goal_id_for(db_session, user_id),
        )


async def test_get_run_has_no_drafts_until_completed(db_session, monkeypatch):
    _patch_pool(monkeypatch)
    user_id, person = await _setup(db_session, email="runpending@outreach.test")
    run = await outreach_service.start_outreach_draft_run(
        db_session,
        user_id=user_id,
        person_id=person.id,
        goal_id=await goal_id_for(db_session, user_id),
    )

    result = await outreach_service.get_outreach_draft_run(
        db_session,
        user_id=user_id,
        person_id=person.id,
        run_id=run.id,
        goal_id=await goal_id_for(db_session, user_id),
    )

    assert result.status.value == "pending"
    assert result.drafts == []


async def test_get_run_returns_the_drafts_once_completed(db_session, monkeypatch):
    from app.db import pipeline_run as pipeline_run_db
    from app.db import pipeline_step as pipeline_step_db

    _patch_pool(monkeypatch)
    user_id, person = await _setup(db_session, email="runcomplete@outreach.test")
    run = await outreach_service.start_outreach_draft_run(
        db_session,
        user_id=user_id,
        person_id=person.id,
        goal_id=await goal_id_for(db_session, user_id),
    )
    # Stand in for the worker: draft, record the step, mark the run done.
    drafts = await outreach_service.draft_outreach(
        db_session,
        user_id=user_id,
        person_id=person.id,
        provider=FakeProvider(DRAFTED),
        goal_id=await goal_id_for(db_session, user_id),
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
        db_session,
        user_id=user_id,
        person_id=person.id,
        run_id=run.id,
        goal_id=await goal_id_for(db_session, user_id),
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
        db_session,
        user_id=user_id,
        person_id=person.id,
        goal_id=await goal_id_for(db_session, user_id),
    )
    second = await outreach_service.start_outreach_draft_run(
        db_session,
        user_id=user_id,
        person_id=person.id,
        goal_id=await goal_id_for(db_session, user_id),
    )

    assert second.id == first.id
    assert len(pool.enqueued) == 1


async def test_drafts_for_different_people_run_side_by_side(db_session, monkeypatch):
    pool = _patch_pool(monkeypatch)
    user_id, person = await _setup(db_session, email="sidebyside@outreach.test")
    other = await _make_person(db_session, user_id, person.company_id, name="Sam Other")

    first = await outreach_service.start_outreach_draft_run(
        db_session,
        user_id=user_id,
        person_id=person.id,
        goal_id=await goal_id_for(db_session, user_id),
    )
    second = await outreach_service.start_outreach_draft_run(
        db_session,
        user_id=user_id,
        person_id=other.id,
        goal_id=await goal_id_for(db_session, user_id),
    )

    assert first.id != second.id
    assert len(pool.enqueued) == 2


async def test_polling_a_run_under_another_person_404s(db_session, monkeypatch):
    from app.db import pipeline_run as pipeline_run_db

    _patch_pool(monkeypatch)
    user_id, person = await _setup(db_session, email="wrongperson@outreach.test")
    other = await _make_person(db_session, user_id, person.company_id, name="Sam Other")
    run = await outreach_service.start_outreach_draft_run(
        db_session,
        user_id=user_id,
        person_id=person.id,
        goal_id=await goal_id_for(db_session, user_id),
    )
    match_run = await pipeline_run_db.create_pipeline_run(
        db_session, user_id=user_id, goal_id=None, kind="company_match"
    )

    for run_id, person_id in ((run.id, other.id), (match_run.id, person.id)):
        with pytest.raises(AppError) as exc_info:
            await outreach_service.get_outreach_draft_run(
                db_session,
                user_id=user_id,
                person_id=person_id,
                run_id=run_id,
                goal_id=await goal_id_for(db_session, user_id),
            )
        assert exc_info.value.code == "outreach_draft_run_not_found"


async def test_active_runs_list_only_what_is_still_in_flight(db_session, monkeypatch):
    from app.db import pipeline_run as pipeline_run_db

    _patch_pool(monkeypatch)
    user_id, person = await _setup(db_session, email="active@outreach.test")
    run = await outreach_service.start_outreach_draft_run(
        db_session,
        user_id=user_id,
        person_id=person.id,
        goal_id=await goal_id_for(db_session, user_id),
    )

    [active] = await outreach_service.list_active_draft_runs(
        db_session,
        user_id=user_id,
        person_id=person.id,
        goal_id=await goal_id_for(db_session, user_id),
    )
    assert (active.id, active.sequence_index) == (run.id, 0)

    await pipeline_run_db.mark_finished(db_session, run_id=run.id, status="completed")
    assert (
        await outreach_service.list_active_draft_runs(
            db_session,
            user_id=user_id,
            person_id=person.id,
            goal_id=await goal_id_for(db_session, user_id),
        )
        == []
    )


async def test_a_queue_outage_fails_the_run_instead_of_leaving_it_pending(db_session, monkeypatch):
    from redis.exceptions import ConnectionError as RedisConnectionError

    from app.db import pipeline_run as pipeline_run_db

    class DownPool:
        async def enqueue_job(self, function: str, *args) -> None:
            raise RedisConnectionError("redis is down")

    monkeypatch.setattr(pipeline_runs_service, "get_arq_pool", lambda: DownPool())
    monkeypatch.setattr(dispatch, "get_arq_pool", lambda: DownPool())
    user_id, person = await _setup(db_session, email="queuedown@outreach.test")

    with pytest.raises(AppError) as exc_info:
        await outreach_service.start_outreach_draft_run(
            db_session,
            user_id=user_id,
            person_id=person.id,
            goal_id=await goal_id_for(db_session, user_id),
        )

    assert (exc_info.value.code, exc_info.value.status_code) == ("queue_unavailable", 503)
    assert (
        await pipeline_run_db.find_active_run(
            db_session, user_id=user_id, goal_id=None, kind="outreach_draft"
        )
        is None
    )


# --------------------------------------------------------------------------
# career arc stories in the prompt
# --------------------------------------------------------------------------


async def _prompt_with_arc(db_session, arc, *, email, **company_overrides):
    """The prompt the writer sent. A company the fake answer's fact does not
    exist for gets an unusable draft, which these tests do not look at."""
    user_id, person = await _setup(db_session, email=email, **company_overrides)
    await career_arc_service.save_career_arc(db_session, user_id=user_id, document=arc)
    provider = FakeProvider(DRAFTED)
    with contextlib.suppress(AppError):
        await outreach_service.draft_outreach(
            db_session,
            user_id=user_id,
            person_id=person.id,
            provider=provider,
            goal_id=await goal_id_for(db_session, user_id),
        )
    return provider.prompts[0], provider.instructions[0]


async def test_prompt_without_a_career_arc_has_no_stories_section(db_session):
    user_id, person = await _setup(db_session, email="noarc@outreach.test")
    provider = FakeProvider(DRAFTED)

    await outreach_service.draft_outreach(
        db_session,
        user_id=user_id,
        person_id=person.id,
        provider=provider,
        goal_id=await goal_id_for(db_session, user_id),
    )

    assert "## Sender's career stories" not in provider.prompts[0]


async def test_prompt_carries_the_story_fields_that_matter(db_session):
    arc = document(
        role(
            "Payly",
            story(
                "Checkout queue rebuild",
                actions="Moved orders to a managed queue.",
                trade_offs="Customers wait 2 seconds for confirmation.",
                outcome="Lost orders fell to 0.2%.",
                limits="One quarter of data.",
                skills=["Python"],
                notes="private rough thought",
                lessons="load test earlier",
            ),
            role="Backend Engineer",
        )
    )

    prompt, _ = await _prompt_with_arc(db_session, arc, email="story@outreach.test")

    assert "## Sender's career stories" in prompt
    assert "- Checkout queue rebuild, Backend Engineer at Payly" in prompt
    assert "Did: Moved orders to a managed queue." in prompt
    assert "Trade-off: Customers wait 2 seconds for confirmation." in prompt
    assert "Result: Lost orders fell to 0.2%." in prompt
    assert "Limit: One quarter of data." in prompt
    assert "private rough thought" not in prompt
    assert "load test earlier" not in prompt


async def test_only_stories_the_user_allows_reach_the_prompt(db_session):
    arc = document(
        role(
            "Payly",
            story("Shared story", skills=["Python"]),
            story("Hidden story", skills=["Python"], use_in_outreach=False),
        )
    )

    prompt, _ = await _prompt_with_arc(db_session, arc, email="hidden@outreach.test")

    assert "Shared story" in prompt
    assert "Hidden story" not in prompt


async def test_at_most_three_stories_are_sent_from_a_big_arc(db_session):
    arc = document(
        role("Payly", *[story(f"Payly story {i}", skills=["Python"]) for i in range(10)]),
        role("Nova", *[story(f"Nova story {i}", skills=["Python"]) for i in range(10)]),
    )

    prompt, _ = await _prompt_with_arc(db_session, arc, email="cap@outreach.test")

    section = prompt.split("## Sender's career stories")[1]
    assert section.count("story ") == 3


async def test_the_stories_closest_to_the_company_are_chosen(db_session):
    arc = document(
        role("Payly", story("Billing migration to MySQL", skills=["MySQL"])),
        role(
            "Nova",
            story(
                "Fixing launch cadence at scale",
                skills=["Postgres"],
                actions="Python platform work",
            ),
        ),
        role("Moodly", story("Mood detection pipeline", skills=["Inference"])),
    )

    prompt, _ = await _prompt_with_arc(db_session, arc, email="relevant@outreach.test")

    section = prompt.split("## Sender's career stories")[1]
    assert "Fixing launch cadence" in section
    assert "Billing migration" not in section
    assert "Mood detection" not in section


async def test_a_long_story_field_is_cut_to_the_description_cap(db_session):
    arc = document(role("Payly", story("Long one", skills=["Python"], outcome="r" * 900)))

    prompt, _ = await _prompt_with_arc(db_session, arc, email="long@outreach.test")

    assert "r" * 400 in prompt
    assert "r" * 401 not in prompt


async def test_how_the_sender_works_comes_from_their_principles(db_session):
    arc = document(
        role("Payly", story("Queue", skills=["Python"])),
        principles=["A number without a method is a guess", "Retries need idempotency"],
    )

    prompt, _ = await _prompt_with_arc(db_session, arc, email="principles@outreach.test")

    assert (
        "How the sender works: A number without a method is a guess; Retries need idempotency"
        in prompt
    )


async def test_an_arc_with_every_story_hidden_adds_no_section(db_session):
    arc = document(role("Payly", story("Hidden", use_in_outreach=False)))

    prompt, _ = await _prompt_with_arc(db_session, arc, email="allhidden@outreach.test")

    assert "## Sender's career stories" not in prompt


async def test_a_chosen_story_brings_the_strength_it_proves_into_the_prompt(db_session):
    proof = story("Onboarding 4 interns", skills=["Python"], actions="Paired with each intern")
    arc = document(
        role("Intimec", proof),
        strengths=[strength("Mentoring", proof, how_it_shows="I teach juniors", source="accepted")],
    )

    prompt, _ = await _prompt_with_arc(db_session, arc, email="strength@outreach.test")

    assert "Strengths these stories show: Mentoring: I teach juniors" in prompt


async def test_a_suggested_strength_is_not_sent_until_accepted(db_session):
    proof = story("Onboarding 4 interns", skills=["Python"])
    arc = document(
        role("Intimec", proof), strengths=[strength("Mentoring", proof, source="suggested")]
    )

    prompt, _ = await _prompt_with_arc(db_session, arc, email="suggested@outreach.test")

    assert "Strengths these stories show" not in prompt


async def test_a_volunteering_story_can_take_a_slot_when_the_company_talks_about_mentoring(
    db_session,
):
    arc = document(
        role("Payly", story("Queue rebuild", skills=["Python"])),
        role("Code Club", story("Weekly coding clinic"), kind="volunteering"),
    )

    prompt, _ = await _prompt_with_arc(
        db_session,
        arc,
        email="slot@outreach.test",
        profile_json={**PROFILE_JSON, "why_reach_out_now": "Hiring mentors for juniors"},
    )

    assert "Weekly coding clinic" in prompt


async def test_a_volunteering_story_stays_out_when_the_company_does_not_point_at_it(db_session):
    arc = document(
        role("Payly", story("Queue rebuild", skills=["Python"])),
        role("Code Club", story("Weekly coding clinic"), kind="volunteering"),
    )

    prompt, _ = await _prompt_with_arc(db_session, arc, email="noslot@outreach.test")

    assert "Weekly coding clinic" not in prompt


async def test_a_company_nothing_in_the_arc_matches_gets_no_stories_section(db_session):
    arc = document(role("Payly", story("Checkout queue rebuild", skills=["Kafka"])))

    prompt, _ = await _prompt_with_arc(
        db_session,
        arc,
        email="unrelated@outreach.test",
        profile_json={
            "what_it_does": "Delivers flowers by subscription.",
            "biggest_challenge": "Seasonal packaging demand.",
            "tech_stack": ["Shopify"],
        },
    )

    assert "## Sender's career stories" not in prompt


async def test_career_stories_come_before_the_resume_work_so_the_model_reads_them_first(db_session):
    arc = document(role("Payly", story("Queue rebuild", skills=["Python"])))

    prompt, instructions = await _prompt_with_arc(db_session, arc, email="order@outreach.test")

    assert prompt.index("## Sender's career stories") < prompt.index("## Sender's recent work")
    assert "prefer them over recent work" in instructions


async def test_a_founder_goal_drafts_about_the_product_not_a_job(db_session):
    from app.journeys.registry import job_for
    from tests.goal_helpers import goal_for

    user_id = await make_user(db_session, "founder-draft@outreach.test")
    await _make_profile(db_session, user_id)
    founder = await goal_for(db_session, user_id, "founder")
    founder.intent = {
        "product": {
            "name": "WAIVS",
            "one_liner": "Agentic surgical journey platform",
            "description": "Automates pre-op and post-op patient communication.",
            "category": "Patient communication",
            "kind": "software",
        }
    }
    company = Company(
        user_id=user_id,
        goal_id=founder.id,
        domain="clinic.com",
        homepage_title="Clinic",
        profile_json=PROFILE_JSON,
    )
    db_session.add(company)
    await db_session.flush()
    rows = await people_db.upsert_people(
        db_session,
        user_id=user_id,
        company_id=company.id,
        people=[
            Person(
                name="Ana Buyer",
                role_category=PersonRole.executive,
                title="COO",
                source="team-page",
            )
        ],
        goal_id=founder.id,
    )
    provider = FakeProvider(FOUNDER_ANSWER)

    await outreach_service.draft_outreach(
        db_session, user_id=user_id, person_id=rows[0].id, provider=provider, goal_id=founder.id
    )

    prompt = provider.prompts[0]
    assert "WAIVS" in prompt and "Automates pre-op" in prompt and "Ana Buyer" in prompt
    assert "The sender is building the product" in provider.instructions[0]
    assert "looking for work" not in provider.instructions[0] and "pgqueue" not in prompt
    assert job_for("founder", "outreach_draft") == "draft_outreach_job"


async def test_a_draft_run_says_what_it_is_doing(db_session, monkeypatch):
    from app.db import pipeline_run as pipeline_run_db
    from app.db import pipeline_step as pipeline_step_db

    _patch_pool(monkeypatch)
    user_id, person = await _setup(db_session, email="runsteps@outreach.test")
    goal_id = await goal_id_for(db_session, user_id)
    run = await outreach_service.start_outreach_draft_run(
        db_session, user_id=user_id, person_id=person.id, goal_id=goal_id
    )

    async def steps() -> list[tuple[str, str, str | None]]:
        result = await outreach_service.get_outreach_draft_run(
            db_session, user_id=user_id, person_id=person.id, run_id=run.id, goal_id=goal_id
        )
        return [(s.label, s.state, s.detail) for s in result.steps]

    assert await steps() == [("Waiting for a free worker", "running", None)]

    await pipeline_run_db.claim_run(db_session, run_id=run.id)
    step = await pipeline_step_db.start_step(
        db_session, pipeline_run_id=run.id, step_name="draft_outreach"
    )
    assert await steps() == [
        ("Reading what we know about them", "done", "Jane Doe, CEO at Acme"),
        ("Writing the email and LinkedIn message", "running", None),
    ]

    await pipeline_step_db.finish_step(db_session, step_id=step.id, status="succeeded", output={})
    await pipeline_run_db.mark_finished(db_session, run_id=run.id, status="completed")
    assert (await steps())[-1] == ("Writing the email and LinkedIn message", "done", None)


class _Sequence(BaseLLMProvider):
    """Gives each answer once, in order, and keeps the prompts it was asked."""

    def __init__(self, *answers: WriterAnswer) -> None:
        self._answers = list(answers)
        self.prompts: list[str] = []
        self.instructions: list[str | None] = []

    async def generate_structured(
        self, prompt: str, schema: type[SchemaT], *, instructions: str | None = None
    ) -> SchemaT:
        self.prompts.append(prompt)
        self.instructions.append(instructions)
        return self._answers.pop(0)


async def _first_draft(db_session, email: str):
    user_id, person = await _setup(db_session, email=email)
    goal_id = await goal_id_for(db_session, user_id)
    await outreach_service.draft_outreach(
        db_session,
        user_id=user_id,
        person_id=person.id,
        provider=FakeProvider(DRAFTED),
        goal_id=goal_id,
    )
    return user_id, person, goal_id


async def test_a_follow_up_that_invents_a_number_is_written_again(db_session):
    user_id, person, goal_id = await _first_draft(db_session, "followcheck@outreach.test")
    invented = ANSWER.model_copy(
        update={"message": ANSWER.message.replace("twice", "for 40 clients")}
    )
    provider = _Sequence(invented, ANSWER)

    drafts = await outreach_service.draft_outreach(
        db_session,
        user_id=user_id,
        person_id=person.id,
        provider=provider,
        sequence_index=1,
        goal_id=goal_id,
    )

    assert len(provider.prompts) == 2 and "40" in provider.prompts[1]
    email = next(d for d in drafts if d.channel == "email")
    assert "40 clients" not in email.body


async def test_a_follow_up_only_needs_an_earlier_email(db_session):
    """Threads agents wrote before only saved the email."""
    user_id, person = await _setup(db_session, email="emailonly@outreach.test")
    goal_id = await goal_id_for(db_session, user_id)
    await outreach_db.upsert_drafts(
        db_session,
        user_id=user_id,
        person_id=person.id,
        drafts=[{"channel": "email", "sequence_index": 0, "subject": "Hello", "body": "Hi"}],
        goal_id=goal_id,
    )

    drafts = await outreach_service.draft_outreach(
        db_session,
        user_id=user_id,
        person_id=person.id,
        provider=_Sequence(ANSWER),
        sequence_index=1,
        goal_id=goal_id,
    )

    assert {d.sequence_index for d in drafts} == {1}
