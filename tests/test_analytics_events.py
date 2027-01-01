"""Which events the real actions send, and when they must send nothing."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.core import analytics
from app.core.errors import AppError
from app.core.llm.provider import get_resume_parse_llm_provider
from app.core.security import create_access_token
from app.core.settings import settings
from app.db import users as users_db
from app.goals import dispatch
from app.goals import service as goals_service
from app.goals.schemas import GoalCreate
from app.journeys.job_seeker import readiness_routes
from app.main import app
from app.pipelines.job_seeker.schemas.readiness import QuestionAnswers
from app.pipelines.meet_people.services import knows
from app.routers import profile as profile_routes
from app.schemas.agents import ProfileDetailsIn, SearchPreferencesIn
from app.schemas.onboarding import OnboardingCompleteIn, OnboardingDraftIn
from app.schemas.profile import ProfileUpsert
from app.services import (
    account_deletion,
    agent_tools,
    auth,
    match_rescore,
    pipeline_runs,
    profile_found,
)
from app.services import profile as profile_service
from app.services.onboarding import complete, drafts
from app.utils.resume_text import PDF_CONTENT_TYPE
from tests.helpers import TEST_PASSWORD, make_user, token_from_email
from tests.test_resume_parse import PARSED, RESUME_LINES, FakeProvider, build_pdf

OWN = {"source", "environment"}


class Recorder:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, Any]]] = []
        self.people: list[str] = []

    def capture(self, event: str, *, distinct_id: str, properties: dict, **_: Any) -> None:
        self.events.append((event, {k: v for k, v in properties.items() if k not in OWN}))
        self.people.append(distinct_id)

    def take(self) -> list[tuple[str, dict[str, Any]]]:
        taken, self.events = self.events, []
        return taken

    async def shutdown(self) -> None:
        return None


class FakePool:
    async def enqueue_job(self, *args: Any, **kwargs: Any) -> None:
        return None


@pytest.fixture
def sent(monkeypatch) -> Recorder:
    recorder = Recorder()
    monkeypatch.setattr(analytics, "_client", recorder)
    monkeypatch.setattr(pipeline_runs, "get_arq_pool", lambda: FakePool())
    monkeypatch.setattr(dispatch, "get_arq_pool", lambda: FakePool())
    monkeypatch.setattr(settings, "agents_enabled", False)
    monkeypatch.setattr(settings, "onboarding_lookup_enabled", False)
    return recorder


def _profile(**fields: Any) -> ProfileUpsert:
    return ProfileUpsert(
        first_name="Ada",
        last_name="Lovelace",
        email="ada@example.com",
        work_preference=["remote"],
        target_roles=["Engineer"],
        **fields,
    )


PASSWORD, GOOGLE = {"method": "password"}, {"method": "google"}


# --- account ---


async def test_password_signup_verify_and_login(db_session, sent, sent_emails):
    await auth.signup(db_session, email="a@example.com", password=TEST_PASSWORD)
    assert sent.take() == [("signed_up", PASSWORD)]

    await auth.verify_email(db_session, token=token_from_email(sent_emails[-1]["body"]))
    assert sent.take() == [("email_verified", PASSWORD)]

    pair = await auth.login(db_session, email="a@example.com", password=TEST_PASSWORD)
    assert sent.take() == [("logged_in", PASSWORD)]

    await auth.refresh(db_session, refresh_token=pair.refresh_token)
    assert sent.take() == []
    user = await users_db.get_user_by_email(db_session, email="a@example.com")
    assert set(sent.people) == {str(user.id)}


async def test_failed_signup_and_login_send_nothing(db_session, sent):
    await make_user(db_session, "a@example.com")
    with pytest.raises(AppError):
        await auth.signup(db_session, email="a@example.com", password=TEST_PASSWORD)
    with pytest.raises(AppError):
        await auth.login(db_session, email="a@example.com", password="wrong-password")
    assert sent.take() == []


async def test_google_sends_all_three_once_then_only_the_login(db_session, sent):
    for _ in range(2):
        await auth.sign_in_with_google(db_session, google_sub="g1", email="g@example.com")
    assert sent.take() == [
        ("signed_up", GOOGLE),
        ("email_verified", GOOGLE),
        ("logged_in", GOOGLE),
        ("logged_in", GOOGLE),
    ]


async def test_google_confirms_an_unverified_password_account(db_session, sent):
    await auth.signup(db_session, email="a@example.com", password=TEST_PASSWORD)
    sent.take()
    await auth.sign_in_with_google(db_session, google_sub="g1", email="a@example.com")
    assert sent.take() == [("email_verified", GOOGLE), ("logged_in", GOOGLE)]


async def test_a_password_reset_counts_as_verified_only_the_first_time(
    db_session, sent, sent_emails
):
    await auth.signup(db_session, email="a@example.com", password=TEST_PASSWORD)
    sent.take()
    for expected in ([("email_verified", PASSWORD)], []):
        await auth.forgot_password(db_session, email="a@example.com")
        token = token_from_email(sent_emails[-1]["body"])
        await auth.reset_password(db_session, token=token, password=TEST_PASSWORD)
        assert sent.take() == expected


async def test_a_deleted_account_is_sent_without_its_id(db_session, sent):
    user_id = await make_user(db_session, "a@example.com")
    with pytest.raises(AppError):
        await account_deletion.delete_account(
            db_session, user_id=user_id, email="a@example.com", password="wrong-password"
        )
    assert sent.take() == []
    await account_deletion.delete_account(
        db_session, user_id=user_id, email="a@example.com", password=TEST_PASSWORD
    )
    assert sent.take() == [("account_deleted", {})]
    assert str(user_id) not in sent.people


# --- onboarding ---


async def test_onboarding_is_started_and_completed_once(db_session, sent):
    user_id = await make_user(db_session, "a@example.com")
    for step in (1, 2):
        await drafts.save_draft(db_session, user_id=user_id, body=OnboardingDraftIn(step=step))
    assert sent.take() == [("onboarding_started", {})]

    founder = {"journey": "founder"}
    body = OnboardingCompleteIn(journey="founder", profile=_profile(), intent={}, title="")
    await complete.complete(db_session, user_id=user_id, body=body)
    # The profile it saves is part of setup, so there is no profile_updated.
    assert sent.take() == [("goal_created", founder), ("onboarding_completed", founder)]

    await complete.complete(db_session, user_id=user_id, body=body)
    await drafts.save_draft(db_session, user_id=user_id, body=OnboardingDraftIn(step=3))
    assert sent.take() == []

    other = body.model_copy(update={"journey": "job_seeker"})
    await complete.complete(db_session, user_id=user_id, body=other)
    assert sent.take() == [("goal_created", {"journey": "job_seeker"})]


# --- goals ---


async def test_goal_status_is_sent_only_when_it_changes(db_session, sent):
    user_id = await make_user(db_session, "a@example.com")
    goal = await goals_service.create_goal(
        db_session, user_id=user_id, body=GoalCreate(journey="founder", title="Customers")
    )
    assert sent.take() == [("goal_created", {"journey": "founder"})]
    with pytest.raises(AppError):
        await goals_service.create_goal(
            db_session, user_id=user_id, body=GoalCreate(journey="founder", title="Customers")
        )
    for change in ("pause", "pause", "resume", "finish"):
        await getattr(goals_service, f"{change}_goal")(db_session, user_id=user_id, goal_id=goal.id)
    assert sent.take() == [
        ("goal_status_changed", {"journey": "founder", "status": status})
        for status in ("paused", "active", "done")
    ]


# --- profile and resume ---


async def test_each_way_to_edit_a_profile_sends_one_event(db_session, sent, monkeypatch):
    async def nothing(*args: Any, **kwargs: Any) -> None:
        return None

    monkeypatch.setattr(match_rescore, "request", nothing)
    monkeypatch.setattr(settings, "match_start_on_profile_save", False)
    user_id = await make_user(db_session, "a@example.com")
    save = {"user_id": user_id, "db": db_session}

    await profile_routes.put_profile(_profile(skills=["Python"]), **save)
    assert sent.take() == []  # The first save creates it.

    once = [("profile_updated", {})]
    await profile_routes.put_profile(_profile(skills=["Python"]), **save)
    assert sent.take() == once
    await readiness_routes.post_answers(QuestionAnswers(years=3), goal_id=uuid4(), **save)
    assert sent.take() == once
    await agent_tools.update_profile_details(
        db_session, user_id=user_id, body=ProfileDetailsIn(headline="Engineer", years=4)
    )
    assert sent.take() == once
    await agent_tools.update_search_preferences(
        db_session, user_id=user_id, body=SearchPreferencesIn(location="Lahore")
    )
    assert sent.take() == once
    await profile_found.decide(db_session, user_id=user_id, accept=["gone"], dismiss=[])
    assert sent.take() == []

    profile = await profile_service.get_profile(db_session, user_id=user_id)
    fact = next(f for f in knows._saved_facts(profile) if f.field == "skills")
    await knows.forget(db_session, user_id=user_id, fact_id=fact.item.id)
    assert sent.take() == once


def test_a_resume_is_sent_only_when_it_was_read(sent):
    app.dependency_overrides[get_resume_parse_llm_provider] = lambda: FakeProvider(PARSED)
    headers = {"Authorization": f"Bearer {create_access_token(uuid4())}"}
    try:
        with TestClient(app) as client:
            for data, status in ((b"not a pdf", 422), (build_pdf(RESUME_LINES), 200)):
                response = client.post(
                    "/api/resume/parse",
                    files={"file": ("resume.pdf", data, PDF_CONTENT_TYPE)},
                    headers=headers,
                )
                assert (response.status_code == 200) == (status == 200)
                assert sent.take() == ([("resume_uploaded", {})] if status == 200 else [])
            assert client.post("/api/resume/parse").status_code == 401
    finally:
        app.dependency_overrides.clear()
