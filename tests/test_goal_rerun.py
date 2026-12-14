"""When agents runs goals, changing what a goal searches for starts a new
search: a changed title alone does not, and nothing changes with agents off."""

from __future__ import annotations

import pytest

from app.goals import runs
from app.goals.schemas import GoalUpdate
from app.services import agent_handoff
from tests.goal_helpers import goal_for
from tests.helpers import make_user


@pytest.fixture
def started(monkeypatch):
    calls: list[tuple] = []

    async def start(db, *, user_id, goal_id, kind, params=None, subject=""):
        calls.append((goal_id, kind))

    monkeypatch.setattr(runs, "start_goal_run", start)
    monkeypatch.setattr(agent_handoff, "enabled", lambda: True)
    return calls


async def test_a_changed_intent_starts_a_new_search(db_session, started):
    user = await make_user(db_session, "rerun@example.com")
    goal = await goal_for(db_session, user)

    await runs.edit_goal(
        db_session,
        user_id=user,
        goal_id=goal.id,
        body=GoalUpdate(intent={"target_roles": ["Data Engineer"]}),
    )

    assert started == [(goal.id, "company_match")]


async def test_a_new_title_alone_does_not(db_session, started):
    user = await make_user(db_session, "title@example.com")
    goal = await goal_for(db_session, user)
    await runs.edit_goal(db_session, user_id=user, goal_id=goal.id, body=GoalUpdate(title="New"))
    assert started == []


async def test_nothing_starts_with_agents_off(db_session, started, monkeypatch):
    monkeypatch.setattr(agent_handoff, "enabled", lambda: False)
    user = await make_user(db_session, "off@example.com")
    goal = await goal_for(db_session, user)
    await runs.edit_goal(
        db_session, user_id=user, goal_id=goal.id, body=GoalUpdate(intent={"target_roles": ["X"]})
    )
    assert started == []
