import pytest

from app.core.errors import AppError
from app.core.settings import settings
from app.goals import service
from app.goals.schemas import GoalCreate, GoalUpdate
from app.journeys import registry
from app.models.pipeline_run import PipelineRun
from app.models.profile import Profile
from tests.goal_helpers import fake_journey
from tests.helpers import make_user


@pytest.fixture(autouse=True)
def journeys(monkeypatch):
    monkeypatch.setitem(registry.JOURNEYS, "fake", fake_journey("fake"))


def _create(title: str, **intent) -> GoalCreate:
    return GoalCreate(journey="fake", title=title, intent=intent)


async def test_create_copies_profile_facts_then_applies_the_request(db_session):
    user_id = await make_user(db_session, "a@example.com")
    db_session.add(
        Profile(
            user_id=user_id, first_name="A", last_name="B", email="a@b.dev", target_roles=["SRE"]
        )
    )
    await db_session.commit()

    goal = await service.create_goal(
        db_session, user_id=user_id, body=_create("Find work", note="x")
    )

    assert goal.intent == {"target_roles": ["SRE"], "note": "x"}
    assert (goal.status, goal.intent_version) == ("active", 1)


async def test_unknown_journey_and_invalid_intent_are_422(db_session):
    user_id = await make_user(db_session, "a@example.com")
    with pytest.raises(AppError) as unknown:
        await service.create_goal(
            db_session, user_id=user_id, body=GoalCreate(journey="nope", title="t")
        )
    with pytest.raises(AppError) as invalid:
        await service.create_goal(db_session, user_id=user_id, body=_create("t", bogus=1))
    assert unknown.value.code == "unknown_journey"
    assert invalid.value.code == "invalid_intent"


async def test_a_fourth_active_goal_is_rejected_and_pausing_frees_a_slot(db_session):
    user_id = await make_user(db_session, "a@example.com")
    goals = [
        await service.create_goal(db_session, user_id=user_id, body=_create(f"goal {n}"))
        for n in range(settings.goals_max_active)
    ]

    with pytest.raises(AppError) as full:
        await service.create_goal(db_session, user_id=user_id, body=_create("one too many"))
    assert full.value.code == "goal_limit_reached"

    await service.pause_goal(db_session, user_id=user_id, goal_id=goals[0].id)
    extra = await service.create_goal(db_session, user_id=user_id, body=_create("one too many"))

    with pytest.raises(AppError) as resume_full:
        await service.resume_goal(db_session, user_id=user_id, goal_id=goals[0].id)
    assert resume_full.value.code == "goal_limit_reached"

    await service.finish_goal(db_session, user_id=user_id, goal_id=extra.id)
    resumed = await service.resume_goal(db_session, user_id=user_id, goal_id=goals[0].id)
    assert resumed.status == "active"


async def test_duplicate_title_in_the_same_journey_is_rejected(db_session):
    user_id = await make_user(db_session, "a@example.com")
    await service.create_goal(db_session, user_id=user_id, body=_create("Find Work"))
    with pytest.raises(AppError) as duplicate:
        await service.create_goal(db_session, user_id=user_id, body=_create("find work"))
    assert duplicate.value.code == "goal_duplicate"


async def test_update_changes_the_title_and_versions_the_intent(db_session):
    user_id = await make_user(db_session, "a@example.com")
    goal = await service.create_goal(db_session, user_id=user_id, body=_create("Old"))

    updated = await service.update_goal(
        db_session,
        user_id=user_id,
        goal_id=goal.id,
        body=GoalUpdate(title="New", intent={"note": "n"}),
    )

    assert (updated.title, updated.intent["note"], updated.intent_version) == ("New", "n", 2)


async def test_another_users_goal_is_404_for_every_action(db_session):
    owner = await make_user(db_session, "owner@example.com")
    other = await make_user(db_session, "other@example.com")
    goal = await service.create_goal(db_session, user_id=owner, body=_create("Mine"))

    actions = [
        service.get_goal(db_session, user_id=other, goal_id=goal.id),
        service.update_goal(db_session, user_id=other, goal_id=goal.id, body=GoalUpdate(title="x")),
        service.pause_goal(db_session, user_id=other, goal_id=goal.id),
        service.resume_goal(db_session, user_id=other, goal_id=goal.id),
        service.finish_goal(db_session, user_id=other, goal_id=goal.id),
        service.delete_goal(db_session, user_id=other, goal_id=goal.id),
    ]
    for action in actions:
        with pytest.raises(AppError) as denied:
            await action
        assert denied.value.status_code == 404

    assert (await service.list_goals(db_session, user_id=other)).items == []
    assert (await service.get_goal(db_session, user_id=owner, goal_id=goal.id)).status == "active"


async def test_delete_removes_the_goal_and_its_runs_only(db_session):
    user_id = await make_user(db_session, "a@example.com")
    keep = await service.create_goal(db_session, user_id=user_id, body=_create("Keep"))
    drop = await service.create_goal(db_session, user_id=user_id, body=_create("Drop"))
    for goal in (keep, drop):
        db_session.add(
            PipelineRun(user_id=user_id, goal_id=goal.id, kind="fake_run", status="completed")
        )
    await db_session.commit()

    await service.delete_goal(db_session, user_id=user_id, goal_id=drop.id)

    from sqlalchemy import select

    runs = (await db_session.execute(select(PipelineRun.goal_id))).scalars().all()
    assert runs == [keep.id]


async def test_routes_are_mounted_and_need_a_session():
    import httpx

    from app.main import app

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        assert (await client.get("/api/goals")).status_code == 401
        assert (await client.post("/api/goals", json={})).status_code == 401
        paths = (await client.get("/openapi.json")).json()["paths"]
    assert {"/api/goals", "/api/goals/{goal_id}", "/api/goals/{goal_id}/pause"} <= paths.keys()


async def test_a_parallel_first_request_gets_the_goal_the_other_one_made(db_session, monkeypatch):
    from app.journeys.job_seeker import service as job_seeker_service

    user_id = await make_user(db_session, "race@example.com")
    original = service.create_goal

    async def lose_the_race(db, *, user_id, body):
        await original(db, user_id=user_id, body=body)
        raise AppError("goal_duplicate", "You already have a goal like this.", status_code=409)

    monkeypatch.setattr(job_seeker_service.goals_service, "create_goal", lose_the_race)

    goal = await job_seeker_service.default_goal(db_session, user_id=user_id)

    assert goal.journey == "job_seeker"


async def test_reorder_sets_priority_and_ignores_goals_that_are_not_the_users(db_session):
    from app.goals.schemas import GoalOrder

    user_id = await make_user(db_session, "order@example.com")
    other = await make_user(db_session, "order-other@example.com")
    await service.create_goal(db_session, user_id=user_id, body=_create("First"))
    second = await service.create_goal(db_session, user_id=user_id, body=_create("Second"))
    foreign = await service.create_goal(db_session, user_id=other, body=_create("Theirs"))

    listed = await service.reorder_goals(
        db_session, user_id=user_id, body=GoalOrder(goal_ids=[second.id, foreign.id])
    )

    assert [g.title for g in listed.items] == ["Second", "First"]
    assert [g.title for g in (await service.list_goals(db_session, user_id=other)).items] == [
        "Theirs"
    ]


async def test_reorder_route_needs_a_session():
    import httpx

    from app.main import app

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        assert (await client.post("/api/goals/order", json={"goal_ids": []})).status_code == 401
