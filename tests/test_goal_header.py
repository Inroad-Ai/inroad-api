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
