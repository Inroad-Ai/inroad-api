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
