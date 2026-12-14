"""POST /api/onboarding/complete: one call saves the profile, makes the goal,
starts the first search and drops the draft. Services get the test's own
session, whose commits are savepoints; the queue is a fake."""

from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.core.errors import AppError
from app.core.security import create_access_token
from app.db import onboarding_drafts as drafts_db
from app.goals import db as goals_db
from app.goals import dispatch
from app.journeys.job_seeker import service as job_seeker_service
from app.main import app
from app.models.pipeline_run import PipelineRun
from app.models.profile import Profile
from app.schemas.onboarding import OnboardingCompleteIn
from app.schemas.profile import ProfileUpsert, WorkPreferenceOption
from app.services import matching as matching_service
from app.services import pipeline_runs
from app.services.onboarding import complete
from tests.helpers import make_user

pytestmark = pytest.mark.asyncio


class FakePool:
    def __init__(self, fail: bool = False):
        self.fail = fail
        self.enqueued: list[tuple] = []

    async def enqueue_job(self, name, *args):
        if self.fail:
            raise OSError("queue down")
        self.enqueued.append((name, args))


@pytest.fixture
def pool(monkeypatch):
    fake = FakePool()
    monkeypatch.setattr(pipeline_runs, "get_arq_pool", lambda: fake)
    monkeypatch.setattr(dispatch, "get_arq_pool", lambda: fake)
    return fake


def _body(journey: str, intent: dict | None = None, **profile) -> OnboardingCompleteIn:
    fields = {
        "first_name": "Ada",
        "last_name": "Lovelace",
        "email": "ada@example.com",
        "work_preference": [WorkPreferenceOption.remote],
        "target_roles": ["Backend Engineer"],
        **profile,
    }
    return OnboardingCompleteIn(
        journey=journey, profile=ProfileUpsert(**fields), intent=intent or {}
    )


async def _count(db, model, user_id) -> int:
    result = await db.execute(
        select(func.count()).select_from(model).where(model.user_id == user_id)
    )
    return int(result.scalar_one())


JOURNEYS = [
    ("job_seeker", {}, "Job search"),
    ("founder", {}, "Founder"),
    ("explore", {"industry": "Climate tech"}, "Explore"),
    ("meet_people", {"who": "Early stage founders", "why": "Learn how they hire"}, "Meet people"),
]


@pytest.mark.parametrize(("journey", "intent", "title"), JOURNEYS)
async def test_each_journey_makes_one_profile_and_one_goal(
    db_session, pool, journey, intent, title
):
    user_id = await make_user(db_session, f"{journey}@done.test")

    out = await complete.complete(db_session, user_id=user_id, body=_body(journey, intent))

    assert out.goal.journey == journey and out.goal.title == title
    assert out.profile.first_name == "Ada"
    assert await _count(db_session, Profile, user_id) == 1
    goals = await goals_db.list_goals(db_session, user_id=user_id)
    assert [g.journey for g in goals] == [journey]
    for key, value in intent.items():
        assert out.goal.intent[key] == value


async def test_only_a_journey_with_a_search_starts_one(db_session, pool):
    started = {}
    for journey, intent, _ in JOURNEYS:
        user_id = await make_user(db_session, f"{journey}@run.test")
        out = await complete.complete(db_session, user_id=user_id, body=_body(journey, intent))
        started[journey] = out.run is not None

    assert started == {
        "job_seeker": True,
        "founder": False,
        "explore": False,
        "meet_people": False,
    }
    assert len(pool.enqueued) == 1


async def test_the_job_goal_carries_the_profile_the_person_confirmed(db_session, pool):
    user_id = await make_user(db_session, "carry@done.test")

    out = await complete.complete(
        db_session, user_id=user_id, body=_body("job_seeker", location="Lisbon")
    )

    assert out.goal.intent["target_roles"] == ["Backend Engineer"]
    assert out.goal.intent["location"] == "Lisbon"


async def test_sending_it_twice_creates_nothing_extra(db_session, pool):
    user_id = await make_user(db_session, "twice@done.test")
    body = _body("job_seeker")

    first = await complete.complete(db_session, user_id=user_id, body=body)
    second = await complete.complete(db_session, user_id=user_id, body=body)

    assert second.goal.id == first.goal.id
    assert second.run is not None and first.run is not None and second.run.id == first.run.id
    assert await _count(db_session, Profile, user_id) == 1
    assert await _count(db_session, PipelineRun, user_id) == 1
    assert len(await goals_db.list_goals(db_session, user_id=user_id)) == 1
    assert len(pool.enqueued) == 1


@pytest.mark.parametrize(
    ("journey", "intent"),
    [("explore", {}), ("explore", {"industry": ""}), ("meet_people", {"why": "x"})],
)
async def test_a_bad_answer_saves_nothing(db_session, pool, journey, intent):
    user_id = await make_user(db_session, "bad@done.test")

    with pytest.raises(AppError) as caught:
        await complete.complete(db_session, user_id=user_id, body=_body(journey, intent))

    assert caught.value.code == "invalid_intent"
    assert await _count(db_session, Profile, user_id) == 0
    assert await goals_db.list_goals(db_session, user_id=user_id) == []


async def test_a_queue_failure_keeps_the_profile_and_goal(db_session, monkeypatch):
    down = FakePool(fail=True)
    monkeypatch.setattr(pipeline_runs, "get_arq_pool", lambda: down)
    monkeypatch.setattr(dispatch, "get_arq_pool", lambda: down)
    user_id = await make_user(db_session, "down@done.test")

    out = await complete.complete(db_session, user_id=user_id, body=_body("job_seeker"))

    assert out.run is None
    assert await _count(db_session, Profile, user_id) == 1
    assert len(await goals_db.list_goals(db_session, user_id=user_id)) == 1


async def test_finishing_drops_the_draft(db_session, pool):
    user_id = await make_user(db_session, "draft@done.test")
    await drafts_db.start_draft(db_session, user_id=user_id, found=[], ttl=timedelta(hours=1))

    await complete.complete(db_session, user_id=user_id, body=_body("explore", {"industry": "AI"}))

    assert await drafts_db.get_draft(db_session, user_id=user_id) is None


async def test_one_user_never_touches_anothers_data(db_session, pool):
    ada = await make_user(db_session, "ada@example.com")
    bob = await make_user(db_session, "bob@example.com")

    await complete.complete(db_session, user_id=ada, body=_body("job_seeker"))
    await complete.complete(
        db_session,
        user_id=bob,
        body=_body("explore", {"industry": "Fintech"}, first_name="Bob", email="bob@example.com"),
    )

    assert [g.journey for g in await goals_db.list_goals(db_session, user_id=ada)] == ["job_seeker"]
    assert [g.journey for g in await goals_db.list_goals(db_session, user_id=bob)] == ["explore"]
    assert await _count(db_session, PipelineRun, bob) == 0
    assert (
        await _count(db_session, Profile, ada) == 1 and await _count(db_session, Profile, bob) == 1
    )


async def test_reading_a_job_search_never_creates_one(db_session, pool):
    user_id = await make_user(db_session, "read@done.test")
    await complete.complete(db_session, user_id=user_id, body=_body("founder"))

    assert await job_seeker_service.current_default_goal(db_session, user_id=user_id) is None
    assert await job_seeker_service.find_default_goal(db_session, user_id=user_id) is None
    assert [g.journey for g in await goals_db.list_goals(db_session, user_id=user_id)] == [
        "founder"
    ]
    assert pool.enqueued == []


async def test_the_first_profile_save_still_makes_the_job_goal(db_session, pool):
    user_id = await make_user(db_session, "legacy@done.test")

    await matching_service.start_first_match(db_session, user_id=user_id)

    goal = await job_seeker_service.find_default_goal(db_session, user_id=user_id)
    assert goal is not None and len(pool.enqueued) == 1


def _headers(user_id) -> dict[str, str]:
    return {"Authorization": f"Bearer {create_access_token(user_id)}"}


def test_the_route_needs_a_session_and_a_known_journey():
    with TestClient(app) as client:
        payload = {"journey": "explore", "profile": {}}
        assert client.post("/api/onboarding/complete", json=payload).status_code == 401
        unknown = {"journey": "astronaut", "profile": {}}
        response = client.post(
            "/api/onboarding/complete", json=unknown, headers=_headers(uuid.uuid4())
        )
        assert response.status_code == 422
