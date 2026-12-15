"""/api/projects: relayed to agents as the signed-in user, whatever the
browser sends; starting or resuming a project gives agents a capability for
that user only. A project agents doesn't hold for them is 404."""

from __future__ import annotations

import uuid

import httpx
from httpx import ASGITransport, AsyncClient

from app.core.auth import require_user_id
from app.main import app
from app.services import agent_capability, agents_client
from tests.test_internal_agents import _Caps


async def test_projects_go_to_agents_as_the_signed_in_user(monkeypatch):
    me, stranger, goal = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    missing_id, project_id = uuid.uuid4(), uuid.uuid4()
    calls: list[tuple] = []

    async def call(method, path, *, scope, json=None, params=None):
        calls.append((method, path, json, params))
        if path.endswith(f"/{missing_id}"):
            return httpx.Response(404)
        if path.endswith("/approve"):
            return httpx.Response(409)
        return httpx.Response(200, json={"id": "p1", "status": "running"})

    caps = _Caps()
    monkeypatch.setattr(agent_capability, "_override", caps)
    monkeypatch.setattr(agents_client, "available", lambda: True)
    monkeypatch.setattr(agents_client, "call", call)
    app.dependency_overrides[require_user_id] = lambda: me
    body = {"goal_id": str(goal), "request": "Find 10 more like Acme", "user_id": str(stranger)}
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            created = await c.post("/api/projects", json=body)
            listed = await c.get("/api/projects")
            missing = await c.get(f"/api/projects/{missing_id}")
            early = await c.post(f"/api/projects/{project_id}/approve")
            spliced = await c.get("/api/projects/..%2Fusers")
    finally:
        app.dependency_overrides.clear()

    assert created.status_code == 202 and listed.status_code == 200
    assert (missing.status_code, early.status_code) == (404, 409)
    # Only a project UUID reaches agents' path; anything else is refused here.
    assert spliced.status_code in (404, 422) and not any("users" in c[1] for c in calls)
    create_call = calls[0]
    assert create_call[2]["user_id"] == str(me) and create_call[2]["goal_id"] == str(goal)
    assert await agent_capability.allows(create_call[2]["capability"], me)
    assert all((c[2] or {}).get("user_id", (c[3] or {}).get("user_id")) == str(me) for c in calls)
