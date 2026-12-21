"""app/jobs/draft_outreach.py: the arq-retry idempotency guard, the failure
path that records the error on the run, and the success path that persists
drafts and the step output. The job opens its own session via
async_session_factory, so tests monkeypatch that to hand back the test's own
db_session instead of a real connection."""

from __future__ import annotations

from contextlib import asynccontextmanager

import pytest

from app.core.errors import AppError
from app.db import outreach as outreach_db
from app.db import pipeline_run as pipeline_run_db
from app.db import pipeline_step as pipeline_step_db
from app.jobs import draft_outreach as draft_outreach_module
from app.jobs import pipeline_job
from app.services import llm_resolver
from app.services import outreach as outreach_service
from tests.goal_helpers import goal_id_for
from tests.helpers import make_user
from tests.test_outreach import DRAFTED, FakeProvider, _make_company, _make_person, _setup

pytestmark = pytest.mark.asyncio


def _patch_session_factory(monkeypatch, db_session) -> None:
    @asynccontextmanager
    async def fake_factory():
        yield db_session

    monkeypatch.setattr(pipeline_job, "async_session_factory", fake_factory)


async def _new_run(db_session, user_id, person_id, sequence_index=0):
    return await pipeline_run_db.create_pipeline_run(
        db_session,
        user_id=user_id,
        goal_id=await goal_id_for(db_session, user_id),
        kind="outreach_draft",
        params={"person_id": str(person_id), "sequence_index": sequence_index},
    )


async def test_job_no_ops_when_run_is_not_pending(db_session, monkeypatch):
    """A run that is already running or finished means this is a retried
    invocation, not a new request, so it must not draft (or bill) again."""
    _patch_session_factory(monkeypatch, db_session)
    user_id, person = await _setup(db_session, email="job-noop@outreach.test")
    run = await _new_run(db_session, user_id, person.id)
    await pipeline_run_db.claim_run(db_session, run_id=run.id)  # already running

    def unreachable_provider():
        raise AssertionError("provider should not build when the run wasn't claimed")

    monkeypatch.setattr(llm_resolver, "get_llm_provider", unreachable_provider)

    await draft_outreach_module.draft_outreach_job(
        {}, str(run.id), str(user_id), str(await goal_id_for(db_session, user_id))
    )

    assert (
        await outreach_db.list_drafts(
            db_session,
            user_id=user_id,
            person_id=person.id,
            goal_id=await goal_id_for(db_session, user_id),
        )
        == []
    )


async def test_job_records_the_error_on_the_run_and_reraises(db_session, monkeypatch):
    _patch_session_factory(monkeypatch, db_session)
    user_id = await make_user(db_session, "job-noprofile@outreach.test")
    company = await _make_company(db_session, user_id)
    person = await _make_person(db_session, user_id, company.id)  # no profile saved
    run = await _new_run(db_session, user_id, person.id)

    monkeypatch.setattr(llm_resolver, "get_llm_provider", lambda: FakeProvider(DRAFTED))

    with pytest.raises(AppError):
        await draft_outreach_module.draft_outreach_job(
            {}, str(run.id), str(user_id), str(await goal_id_for(db_session, user_id))
        )

    fetched = await pipeline_run_db.get_pipeline_run(db_session, user_id=user_id, run_id=run.id)
    assert fetched.status == "failed"
    assert fetched.error_code == "profile_not_found"
    assert fetched.error  # the user-facing message, not the code


async def test_job_persists_drafts_and_step_output_on_success(db_session, monkeypatch):
    _patch_session_factory(monkeypatch, db_session)
    user_id, person = await _setup(db_session, email="job-success@outreach.test")
    run = await _new_run(db_session, user_id, person.id)

    monkeypatch.setattr(llm_resolver, "get_llm_provider", lambda: FakeProvider(DRAFTED))

    await draft_outreach_module.draft_outreach_job(
        {}, str(run.id), str(user_id), str(await goal_id_for(db_session, user_id))
    )

    fetched = await pipeline_run_db.get_pipeline_run(db_session, user_id=user_id, run_id=run.id)
    assert fetched.status == "completed"
    assert fetched.error is None

    drafts = await outreach_db.list_drafts(
        db_session,
        user_id=user_id,
        person_id=person.id,
        goal_id=await goal_id_for(db_session, user_id),
    )
    assert len(drafts) == 2

    step = await pipeline_step_db.get_latest_step(
        db_session, pipeline_run_id=run.id, step_name="draft_outreach"
    )
    assert step.status == "succeeded"
    assert step.output["sequence_index"] == 0
    assert len(step.output["draft_ids"]) == 2


async def test_job_result_is_pollable_through_the_service(db_session, monkeypatch):
    _patch_session_factory(monkeypatch, db_session)
    user_id, person = await _setup(db_session, email="job-pollable@outreach.test")
    run = await _new_run(db_session, user_id, person.id)
    monkeypatch.setattr(llm_resolver, "get_llm_provider", lambda: FakeProvider(DRAFTED))

    await draft_outreach_module.draft_outreach_job(
        {}, str(run.id), str(user_id), str(await goal_id_for(db_session, user_id))
    )

    result = await outreach_service.get_outreach_draft_run(
        db_session,
        user_id=user_id,
        person_id=person.id,
        run_id=run.id,
        goal_id=await goal_id_for(db_session, user_id),
    )
    assert result.status.value == "completed"
    assert len(result.drafts) == 2


async def _connect_openai(db_session, user_id) -> None:
    import httpx

    from app.db import llm_assignments as llm_assignments_db
    from app.services.connectors import connections as connections_service

    client = httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(200)))
    await connections_service.save_connection(
        db_session, user_id=user_id, provider="openai", api_key="sk-user", client=client
    )
    await llm_assignments_db.upsert_assignment(
        db_session, user_id=user_id, purpose="outreach_draft", provider="openai", model="gpt-x"
    )


@pytest.fixture
def fernet_key(monkeypatch):
    from cryptography.fernet import Fernet

    from app.core.settings import settings

    monkeypatch.setattr(settings, "fernet_key", Fernet.generate_key().decode())


async def test_job_drafts_with_the_users_own_key_and_closes_it(db_session, monkeypatch, fernet_key):
    _patch_session_factory(monkeypatch, db_session)
    user_id, person = await _setup(db_session, email="job-byok@outreach.test")
    await _connect_openai(db_session, user_id)
    run = await _new_run(db_session, user_id, person.id)

    class UserProvider(FakeProvider):
        closed = False

        async def aclose(self) -> None:
            UserProvider.closed = True

    built: dict = {}

    def build(**kwargs):
        built.update(kwargs)
        return UserProvider(DRAFTED)

    monkeypatch.setattr(llm_resolver, "build_llm_provider", build)

    def platform_provider():
        raise AssertionError("the platform key must not be used when the user assigned one")

    monkeypatch.setattr(llm_resolver, "get_llm_provider", platform_provider)

    await draft_outreach_module.draft_outreach_job(
        {}, str(run.id), str(user_id), str(await goal_id_for(db_session, user_id))
    )

    assert (built["provider"], built["api_key"], built["model"]) == ("openai", "sk-user", "gpt-x")
    assert UserProvider.closed is True
    fetched = await pipeline_run_db.get_pipeline_run(db_session, user_id=user_id, run_id=run.id)
    assert fetched.status == "completed"


async def test_a_rejected_user_key_fails_the_run_with_its_own_code(
    db_session, monkeypatch, fernet_key
):
    from app.services.connectors import connections as connections_service

    _patch_session_factory(monkeypatch, db_session)
    user_id, person = await _setup(db_session, email="job-badkey@outreach.test")
    await _connect_openai(db_session, user_id)
    await connections_service.mark_connection_invalid(
        db_session, user_id=user_id, provider="openai"
    )
    run = await _new_run(db_session, user_id, person.id)

    with pytest.raises(AppError):
        await draft_outreach_module.draft_outreach_job(
            {}, str(run.id), str(user_id), str(await goal_id_for(db_session, user_id))
        )

    fetched = await pipeline_run_db.get_pipeline_run(db_session, user_id=user_id, run_id=run.id)
    assert fetched.error_code == "llm_user_key_rejected"
    assert "openai" in fetched.error


async def test_an_unexpected_failure_is_recorded_without_its_internals(db_session, monkeypatch):
    _patch_session_factory(monkeypatch, db_session)
    user_id, person = await _setup(db_session, email="job-crash@outreach.test")
    run = await _new_run(db_session, user_id, person.id)
    monkeypatch.setattr(
        llm_resolver,
        "get_llm_provider",
        lambda: FakeProvider(RuntimeError("db host 10.0.0.5 refused")),
    )

    with pytest.raises(RuntimeError):
        await draft_outreach_module.draft_outreach_job(
            {}, str(run.id), str(user_id), str(await goal_id_for(db_session, user_id))
        )

    fetched = await pipeline_run_db.get_pipeline_run(db_session, user_id=user_id, run_id=run.id)
    assert fetched.error_code == "internal_error"
    assert "10.0.0.5" not in fetched.error


async def test_a_platform_misconfiguration_keeps_its_code_but_not_its_message(
    db_session, monkeypatch
):
    from app.core.llm.base import LLMAuthenticationError

    _patch_session_factory(monkeypatch, db_session)
    user_id, person = await _setup(db_session, email="job-nokey@outreach.test")
    run = await _new_run(db_session, user_id, person.id)

    def unconfigured():
        raise LLMAuthenticationError("MODELSCOPE_API_KEY is not set")

    monkeypatch.setattr(llm_resolver, "get_llm_provider", unconfigured)

    with pytest.raises(LLMAuthenticationError):
        await draft_outreach_module.draft_outreach_job(
            {}, str(run.id), str(user_id), str(await goal_id_for(db_session, user_id))
        )

    fetched = await pipeline_run_db.get_pipeline_run(db_session, user_id=user_id, run_id=run.id)
    assert fetched.error_code == "llm_authentication_failed"
    assert "MODELSCOPE_API_KEY" not in fetched.error


async def test_job_checks_automatic_sending_after_a_first_draft(db_session, monkeypatch):
    from app.outreach_auto import db as auto_db
    from app.schemas.settings import SendingMode
    from app.services import settings as settings_service

    _patch_session_factory(monkeypatch, db_session)
    user_id, person = await _setup(db_session, email="job-auto@outreach.test")
    goal_id = await goal_id_for(db_session, user_id)
    await settings_service.update_settings(
        db_session, user_id=user_id, sending_mode=SendingMode.automatic
    )
    run = await _new_run(db_session, user_id, person.id)
    monkeypatch.setattr(llm_resolver, "get_llm_provider", lambda: FakeProvider(DRAFTED))

    await draft_outreach_module.draft_outreach_job({}, str(run.id), str(user_id), str(goal_id))

    rows, _ = await auto_db.list_log(
        db_session, user_id=user_id, goal_id=goal_id, limit=10, offset=0
    )
    assert [(r.action, r.person_id) for r in rows] == [("skipped", person.id)]


async def test_a_failing_automatic_check_does_not_fail_the_draft_run(db_session, monkeypatch):
    _patch_session_factory(monkeypatch, db_session)
    user_id, person = await _setup(db_session, email="job-auto-bug@outreach.test")
    run = await _new_run(db_session, user_id, person.id)
    monkeypatch.setattr(llm_resolver, "get_llm_provider", lambda: FakeProvider(DRAFTED))

    async def broken(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(draft_outreach_module.auto_send, "consider_first_message", broken)

    await draft_outreach_module.draft_outreach_job(
        {}, str(run.id), str(user_id), str(await goal_id_for(db_session, user_id))
    )

    fetched = await pipeline_run_db.get_pipeline_run(db_session, user_id=user_id, run_id=run.id)
    assert fetched.status == "completed"
