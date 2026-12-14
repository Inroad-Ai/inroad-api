"""/internal/v1: inroad-agents' tools. Service token only, scoped, every read
and write limited to the user named, and run writes only on a run handed off
to agents."""

from __future__ import annotations

import uuid

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.inbound_auth.service_auth import get_service_auth
from app.core.inbound_auth.service_auth_keys import build_binding
from app.core.settings import settings
from app.db import pipeline_run as pipeline_run_db
from app.db.session import get_db
from app.main import app
from tests.agents_tokens import AGENTS, Issuer, bearer, trusted
from tests.goal_helpers import goal_id_for
from tests.helpers import make_user

STRANGER = Issuer("inroad-web", "k-web")


@pytest.fixture
async def client(db_session, monkeypatch):
    app.dependency_overrides[get_db] = lambda: db_session
    app.dependency_overrides[get_service_auth] = lambda: build_binding(trusted(AGENTS.entry()))
    monkeypatch.setattr(settings, "agents_callers", ["inroad-agents"])
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test", headers=bearer()
        ) as c:
            yield c
    finally:
        app.dependency_overrides.clear()


async def test_without_keys_is_503(client):
    app.dependency_overrides[get_service_auth] = lambda: None
    response = await client.get(f"/internal/v1/users/{uuid.uuid4()}/context")
    assert response.status_code == 503


async def test_untrusted_issuer_is_401(client):
    response = await client.get(
        f"/internal/v1/users/{uuid.uuid4()}/context", headers=bearer(issuer=STRANGER)
    )
    assert response.status_code == 401


async def test_write_needs_write_scope(client, db_session):
    user = await make_user(db_session, "scope@example.com")
    response = await client.post(
        f"/internal/v1/users/{user}/goals/order",
        json={"goal_ids": [str(uuid.uuid4())]},
        headers=bearer("tools:read"),
    )
    assert response.json()["error"]["code"] == "insufficient_scope"


async def test_context_has_goals_and_no_personal_details(client, db_session):
    user = await make_user(db_session, "ctx@example.com")
    goal_id = await goal_id_for(db_session, user)
    body = (await client.get(f"/internal/v1/users/{user}/context")).json()
    assert [g["id"] for g in body["goals"]] == [str(goal_id)]
    assert "email" not in str(body)


async def test_llm_choice_defaults_to_platform(client, db_session):
    user = await make_user(db_session, "llm@example.com")
    body = (await client.get(f"/internal/v1/users/{user}/llm/agent_concierge")).json()
    assert body == {"source": "platform", "provider": None, "model": None, "api_key": None}


async def test_unknown_purpose_is_rejected(client):
    response = await client.get(f"/internal/v1/users/{uuid.uuid4()}/llm/outreach_draft")
    assert response.status_code == 422


async def test_save_matches_on_own_goal(client, db_session):
    user = await make_user(db_session, "save@example.com")
    goal_id = await goal_id_for(db_session, user)
    response = await client.post(
        f"/internal/v1/users/{user}/goals/{goal_id}/matches",
        json={"matches": [{"domain": "Example.COM", "fit_score": 80, "fit_reasons": ["role"]}]},
    )
    assert response.status_code == 200
    assert len(response.json()["company_ids"]) == 1


async def test_save_matches_on_someone_elses_goal_is_404(client, db_session):
    owner = await make_user(db_session, "owner@example.com")
    other = await make_user(db_session, "other@example.com")
    goal_id = await goal_id_for(db_session, owner)
    response = await client.post(
        f"/internal/v1/users/{other}/goals/{goal_id}/matches",
        json={"matches": [{"domain": "x.example"}]},
    )
    assert response.status_code == 404


async def test_finish_only_a_handed_off_running_run(client, db_session):
    user = await make_user(db_session, "run@example.com")
    goal_id = await goal_id_for(db_session, user)
    run = await pipeline_run_db.create_pipeline_run(
        db_session, user_id=user, goal_id=goal_id, kind="company_match"
    )
    body = {"user_id": str(user), "status": "completed"}
    assert (await client.post(f"/internal/v1/runs/{run.id}/finish", json=body)).status_code == 404

    await pipeline_run_db.claim_run(db_session, run_id=run.id)
    await pipeline_run_db.mark_handed_off(
        db_session, user_id=user, run_id=run.id, to="inroad-agents"
    )
    assert (await client.post(f"/internal/v1/runs/{run.id}/finish", json=body)).status_code == 204

    stranger = {"user_id": str(uuid.uuid4()), "status": "completed"}
    assert (
        await client.post(f"/internal/v1/runs/{run.id}/finish", json=stranger)
    ).status_code == 404


async def test_reorder_sets_priority(client, db_session):
    user = await make_user(db_session, "order@example.com")
    first = await goal_id_for(db_session, user)
    response = await client.post(
        f"/internal/v1/users/{user}/goals/order", json={"goal_ids": [str(first)]}
    )
    assert response.status_code == 204
    body = (await client.get(f"/internal/v1/users/{user}/context")).json()
    assert body["goals"][0]["priority"] == 1


async def test_ask_is_503_when_agents_disabled(db_session, monkeypatch):
    monkeypatch.setattr(settings, "agents_enabled", False)
    from app.core.auth import require_user_id

    app.dependency_overrides[require_user_id] = lambda: uuid.uuid4()
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            response = await c.post("/api/ask/threads/thread-0001/messages", json={"text": "hi"})
        assert response.status_code == 503
    finally:
        app.dependency_overrides.clear()


async def test_match_url_must_be_http(client, db_session):
    user = await make_user(db_session, "url@example.com")
    goal_id = await goal_id_for(db_session, user)
    response = await client.post(
        f"/internal/v1/users/{user}/goals/{goal_id}/matches",
        json={"matches": [{"domain": "x.example", "matched_role_url": "javascript:alert(1)"}]},
    )
    assert response.status_code == 422


def test_resume_is_rate_limited_like_messages():
    from app.routers.ask import router

    limited = {
        route.path: any(
            "limit" in getattr(d.dependency, "__qualname__", "") for d in route.dependencies
        )
        for route in router.routes
    }
    assert limited["/api/ask/threads/{thread_id}/messages"]
    assert limited["/api/ask/threads/{thread_id}/resume"]
