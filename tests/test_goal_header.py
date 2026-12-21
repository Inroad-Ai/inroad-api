"""The web sends the goal the person has selected as X-Inroad-Goal. Routes
without a goal in the path act on it when it is one of the person's own job
searches; anything else falls back to their default job search, as before."""

from __future__ import annotations

import uuid

from starlette.requests import Request

from app.journeys.job_seeker import service as job_seeker_service
from app.journeys.job_seeker.scope import current_goal_id
from tests.goal_helpers import goal_for
from tests.helpers import make_user


def _request(goal: str | None) -> Request:
    headers = [(b"x-inroad-goal", goal.encode())] if goal else []
    return Request({"type": "http", "path_params": {}, "headers": headers})


async def test_the_selected_job_search_is_used(db_session):
    from app.goals import db as goals_db

    user = await make_user(db_session, "header@goal.test")
    default = await job_seeker_service.default_goal(db_session, user_id=user)
    second = await goals_db.create_goal(
        db_session, user_id=user, journey="job_seeker", title="Second search", intent={}
    )

    assert await current_goal_id(_request(str(second.id)), user, db_session) == second.id
    assert await current_goal_id(_request(None), user, db_session) == default.id


async def test_anything_else_falls_back_to_the_default(db_session):
    user = await make_user(db_session, "header-fallback@goal.test")
    other = await make_user(db_session, "header-other@goal.test")
    default = await job_seeker_service.default_goal(db_session, user_id=user)
    founder = await goal_for(db_session, user, "founder")
    theirs = await job_seeker_service.default_goal(db_session, user_id=other)

    for value in (str(founder.id), str(theirs.id), "not-a-uuid", str(uuid.uuid4())):
        assert await current_goal_id(_request(value), user, db_session) == default.id


async def test_review_and_messages_follow_a_selected_founder_goal(db_session):
    from app.journeys.job_seeker.scope import selected_goal_id

    user = await make_user(db_session, "header-founder@goal.test")
    other = await make_user(db_session, "header-founder-other@goal.test")
    default = await job_seeker_service.default_goal(db_session, user_id=user)
    founder = await goal_for(db_session, user, "founder")
    theirs = await goal_for(db_session, other, "founder")

    assert await selected_goal_id(_request(str(founder.id)), user, db_session) == founder.id
    assert await selected_goal_id(_request(str(theirs.id)), user, db_session) == default.id
    assert await selected_goal_id(_request(None), user, db_session) == default.id


async def test_person_actions_follow_a_selected_meet_people_goal(db_session):
    """A meet people person lives in a meet people goal: marking them wrong or
    contacted must not fall back to a job search the person may not have."""
    from app.journeys.job_seeker.scope import selected_goal_id

    user = await make_user(db_session, "header-meet@goal.test")
    meet = await goal_for(db_session, user, "meet_people")

    assert await selected_goal_id(_request(str(meet.id)), user, db_session) == meet.id


async def test_the_latest_match_follows_the_selected_job_search(db_session):
    """Home and Companies poll /api/companies/match/latest, which has no goal in its path."""
    from app.db import pipeline_run as pipeline_run_db
    from app.goals import db as goals_db
    from app.routers.companies_match import get_latest_match

    user = await make_user(db_session, "header-match@goal.test")
    default = await job_seeker_service.default_goal(db_session, user_id=user)
    second = await goals_db.create_goal(
        db_session, user_id=user, journey="job_seeker", title="Second search", intent={}
    )
    old = await pipeline_run_db.create_pipeline_run(
        db_session, user_id=user, goal_id=default.id, kind="company_match"
    )
    new = await pipeline_run_db.create_pipeline_run(
        db_session, user_id=user, goal_id=second.id, kind="company_match"
    )

    async def latest(goal: str | None):
        found = await get_latest_match(_request(goal), user_id=user, db=db_session)
        return found.id

    assert await latest(str(second.id)) == new.id
    assert await latest(None) == old.id


async def test_a_match_on_the_default_search_reads_the_profile_as_it_is_now(
    db_session, monkeypatch
):
    """The web always sends the selected goal, so the default search's copy of
    the profile is refreshed when a match starts, not only on a headerless read."""
    from app.goals import db as goals_db
    from app.schemas.profile import ProfileUpsert, WorkPreferenceOption
    from app.services import matching as matching_service
    from app.services import profile as profile_service
    from tests.test_matching import _patch_pool

    _patch_pool(monkeypatch)
    user = await make_user(db_session, "header-intent@goal.test")
    base = {"first_name": "A", "last_name": "B", "email": "a@example.com"}
    await profile_service.save_profile(
        db_session, user_id=user, data=ProfileUpsert(**base, target_roles=["QA"])
    )
    default = await job_seeker_service.default_goal(db_session, user_id=user)
    second = await goals_db.create_goal(
        db_session,
        user_id=user,
        journey="job_seeker",
        title="Second search",
        intent={"target_roles": ["Designer"]},
    )
    await profile_service.save_profile(
        db_session,
        user_id=user,
        data=ProfileUpsert(
            **base,
            target_roles=["QA"],
            location="London, United Kingdom",
            work_preference=[WorkPreferenceOption.remote],
        ),
    )

    await matching_service.start_match_run(db_session, user_id=user, goal_id=default.id)
    await matching_service.start_match_run(db_session, user_id=user, goal_id=second.id)

    refreshed = await goals_db.get_goal(db_session, user_id=user, goal_id=default.id)
    untouched = await goals_db.get_goal(db_session, user_id=user, goal_id=second.id)
    assert refreshed.intent["location"] == "London, United Kingdom"
    assert refreshed.intent["work_preference"] == ["remote"]
    assert untouched.intent == {"target_roles": ["Designer"]}
