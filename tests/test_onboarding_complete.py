"""POST /api/onboarding/complete: one call saves the profile, makes the goal,
starts the first search and drops the draft. Services get the test's own
session, whose commits are savepoints; the queue is a fake."""

from __future__ import annotations

from datetime import timedelta

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.core.errors import AppError
from app.core.security import create_access_token
from app.db import onboarding_drafts as drafts_db
from app.db import pipeline_run as pipeline_run_db
from app.db.session import get_db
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
from app.services import profile as profile_service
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


def _body(
    journey: str, intent: dict | None = None, title: str = "", **profile
) -> OnboardingCompleteIn:
    fields = {
        "first_name": "Ada",
        "last_name": "Lovelace",
        "email": "ada@example.com",
        "work_preference": [WorkPreferenceOption.remote],
        "target_roles": ["Backend Engineer"],
        **profile,
    }
    return OnboardingCompleteIn(
        journey=journey, profile=ProfileUpsert(**fields), intent=intent or {}, title=title
    )


async def _count(db, model, user_id) -> int:
    result = await db.execute(
        select(func.count()).select_from(model).where(model.user_id == user_id)
    )
    return int(result.scalar_one())


JOURNEYS = [
    ("job_seeker", {}, "Job search"),
    ("founder", {}, "Founder"),
    ("explore", {"industry": "Climate tech"}, "Explore Climate tech"),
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
        # Who to meet is enough to search: the goal holds it.
        "meet_people": True,
    }
    assert len(pool.enqueued) == 2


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
    [
        ("explore", {}),
        ("explore", {"industry": ""}),
        ("explore", {"industry": "   "}),
        ("meet_people", {"who": "  "}),
        ("meet_people", {"why": "x"}),
    ],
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


async def test_the_goal_is_titled_with_the_persons_sentence(db_session, pool):
    user_id = await make_user(db_session, "title@done.test")
    title = "Find my first customers"

    out = await complete.complete(
        db_session, user_id=user_id, body=_body("founder", {}, title=f"  {title} ")
    )
    blank = await make_user(db_session, "blank@done.test")
    other = await complete.complete(
        db_session, user_id=blank, body=_body("founder", {}, title="  ")
    )

    assert (out.goal.title, other.goal.title) == (title, "Founder")


async def test_an_explore_goal_is_named_after_its_industry(db_session, pool):
    user_id = await make_user(db_session, "industry-title@done.test")
    out = await complete.complete(
        db_session,
        user_id=user_id,
        body=_body("explore", {"industry": "Health tech"}, title="Explore an industry"),
    )
    assert out.goal.title == "Explore Health tech"


async def test_a_profile_without_a_goal_is_replaced_by_the_submitted_one(db_session, pool):
    user_id = await make_user(db_session, "stale@done.test")
    await profile_service.save_profile(
        db_session, user_id=user_id, data=_body("explore", first_name="Old").profile
    )

    out = await complete.complete(
        db_session, user_id=user_id, body=_body("explore", {"industry": "AI"}, first_name="New")
    )
    again = await complete.complete(
        db_session, user_id=user_id, body=_body("explore", {"industry": "AI"}, first_name="Newer")
    )

    assert out.profile.first_name == "New"
    assert again.profile.first_name == "New"  # a goal exists now: the stored one stays


async def test_a_second_journey_keeps_the_stored_profile(db_session, pool):
    user_id = await make_user(db_session, "second@done.test")
    first = await complete.complete(db_session, user_id=user_id, body=_body("job_seeker"))

    out = await complete.complete(
        db_session,
        user_id=user_id,
        body=_body("explore", {"industry": "AI"}, first_name="Other", target_roles=[]),
    )

    assert out.profile == first.profile
    assert out.profile.target_roles == ["Backend Engineer"]
    assert len(await goals_db.list_goals(db_session, user_id=user_id)) == 2


async def test_the_losing_request_of_two_simultaneous_submits_still_answers(
    db_session, pool, monkeypatch
):
    user_id = await make_user(db_session, "race@done.test")
    winner = await complete.complete(db_session, user_id=user_id, body=_body("job_seeker"))
    real_find = pipeline_run_db.find_active_run
    calls = 0

    async def blind_once(*args, **kwargs):
        nonlocal calls
        calls += 1
        return None if calls == 1 else await real_find(*args, **kwargs)

    async def lose(*args, **kwargs):
        raise IntegrityError("insert", {}, Exception("duplicate"))

    monkeypatch.setattr(pipeline_run_db, "find_active_run", blind_once)
    monkeypatch.setattr(pipeline_run_db, "create_pipeline_run", lose)

    loser = await complete.complete(db_session, user_id=user_id, body=_body("job_seeker"))

    assert loser.run is not None and winner.run is not None and loser.run.id == winner.run.id
    assert loser.goal.id == winner.goal.id


def _headers(user_id) -> dict[str, str]:
    return {"Authorization": f"Bearer {create_access_token(user_id)}"}


async def test_the_route_needs_a_session_and_a_known_journey(db_session, pool):
    user_id = await make_user(db_session, "http@done.test")
    app.dependency_overrides[get_db] = lambda: db_session
    payload = _body("explore", {"industry": "AI"}).model_dump(mode="json")
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
            anonymous = await http.post("/api/onboarding/complete", json=payload)
            unknown = await http.post(
                "/api/onboarding/complete",
                json={**payload, "journey": "astronaut"},
                headers=_headers(user_id),
            )
            ok = await http.post(
                "/api/onboarding/complete", json=payload, headers=_headers(user_id)
            )
    finally:
        app.dependency_overrides.pop(get_db, None)

    assert (anonymous.status_code, unknown.status_code, ok.status_code) == (401, 422, 200)
    assert ok.json()["goal"]["journey"] == "explore"
    assert ok.json()["run"] is None
