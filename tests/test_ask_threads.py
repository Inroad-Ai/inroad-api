"""Opening and deleting an Ask thread: relayed to agents for the signed-in
user only, whatever the browser sends; a thread that isn't theirs is 404."""

from __future__ import annotations

import uuid

import httpx
from httpx import ASGITransport, AsyncClient

from app.core.auth import require_user_id
from app.main import app
from app.services import agents_client


async def test_open_and_delete_go_to_agents_as_the_signed_in_user(monkeypatch):
    me = uuid.uuid4()
    calls: list[tuple] = []

    async def call(method, path, *, scope, json=None, params=None):
        calls.append((method, path, params))
        if path.endswith("/thread-others"):
            return httpx.Response(404)
        if method == "DELETE":
            return httpx.Response(204)
        return httpx.Response(200, json={"items": [{"role": "user", "text": "hi"}]})

    monkeypatch.setattr(agents_client, "available", lambda: True)
    monkeypatch.setattr(agents_client, "call", call)
    app.dependency_overrides[require_user_id] = lambda: me
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            opened = await c.get(
                "/api/ask/threads/thread-mine1/messages", params={"user_id": str(uuid.uuid4())}
            )
            removed = await c.delete("/api/ask/threads/thread-mine1")
            missing = await c.delete("/api/ask/threads/thread-others")
    finally:
        app.dependency_overrides.clear()

    assert opened.json() == {"items": [{"role": "user", "text": "hi"}]}
    assert removed.status_code == 204 and missing.status_code == 404
    assert all(params == {"user_id": str(me)} for _, _, params in calls)


async def test_approving_in_ask_gives_agents_a_capability_long_enough_for_a_project(monkeypatch):
    from app.routers import ask
    from app.services import agent_capability

    ttls: list[int] = []

    async def mint(user_id, *, ttl_seconds=agent_capability.TURN_TTL_SECONDS):
        ttls.append(ttl_seconds)
        return "cap"

    async def stream(*args, **kwargs):
        async def empty():
            yield b""

        return empty()

    monkeypatch.setattr(agents_client, "available", lambda: True)
    monkeypatch.setattr(agent_capability, "mint", mint)
    monkeypatch.setattr(ask.agents_client, "stream", stream)
    app.dependency_overrides[require_user_id] = lambda: uuid.uuid4()
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            await c.post(
                "/api/ask/threads/thread-mine1/resume",
                json={"approval_id": "a1", "decision": "approve"},
            )
    finally:
        app.dependency_overrides.clear()

    assert ttls == [agent_capability.LONG_WORK_TTL_SECONDS]
