from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from starlette.requests import Request

from app.admin_panel import actions
from app.admin_panel.schemas import PeerState, SensitiveRequest
from app.core.admin_audit import AdminAuditOutcome
from app.core.admin_auth import AdminActor
from app.core.errors import AppError
from app.models.admin_user import AdminUser


@pytest.fixture
def rebuild_context(monkeypatch):
    db = SimpleNamespace(commit=AsyncMock())
    audit = AsyncMock(return_value=uuid4())
    monkeypatch.setattr(actions, "audit", audit)
    actor = AdminActor(
        user=AdminUser(id=uuid4(), role="owner"),
        session_id=uuid4(),
        session_expires_at=datetime.now(UTC) + timedelta(hours=1),
    )
    request = Request({"type": "http", "headers": []})
    body = SensitiveRequest(reason="bug_investigation", case_reference="CASE-1")
    return db, audit, actor, request, body


def peer_response(monkeypatch, state, result):
    call = AsyncMock(
        return_value=(
            result,
            PeerState(service="inroad-intelligence", state=state, checked_at=datetime.now(UTC)),
        )
    )
    monkeypatch.setattr(actions.peers, "call", call)
    return call


@pytest.mark.asyncio
@pytest.mark.parametrize("peer_state", ["unavailable", "forbidden", "not_configured"])
async def test_feed_rebuild_failure_is_audited_and_returns_an_error(
    monkeypatch, rebuild_context, peer_state
):
    db, audit, actor, request, body = rebuild_context
    peer_response(monkeypatch, peer_state, None)
    with pytest.raises(AppError) as caught:
        await actions.rebuild_feed(db, request, actor, body)
    assert caught.value.status_code == 503
    assert audit.await_args.kwargs["outcome"] == AdminAuditOutcome.FAILED
    db.commit.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("result", [None, {}, [], {"state": "unavailable"}, {"state": []}])
async def test_feed_rebuild_invalid_response_is_not_reported_as_success(
    monkeypatch, rebuild_context, result
):
    db, audit, actor, request, body = rebuild_context
    peer_response(monkeypatch, "ok", result)
    with pytest.raises(AppError) as caught:
        await actions.rebuild_feed(db, request, actor, body)
    assert caught.value.status_code == 503
    assert audit.await_args.kwargs["outcome"] == AdminAuditOutcome.FAILED
    db.commit.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["queued", "already_running"])
async def test_feed_rebuild_preserves_accepted_peer_state(monkeypatch, rebuild_context, state):
    db, audit, actor, request, body = rebuild_context
    call = peer_response(monkeypatch, "ok", {"state": state})
    response = await actions.rebuild_feed(db, request, actor, body)
    assert response.state == state
    assert audit.await_args.kwargs["outcome"] == AdminAuditOutcome.SUCCEEDED
    db.commit.assert_awaited_once()
    call.assert_awaited_once_with(
        "inroad-intelligence",
        "POST",
        "/admin/v1/feed/rebuild",
        actor_id=str(actor.user.id),
        reason=body.reason.value,
        scope=actions.peers.ADMIN_WRITE_SCOPE,
    )
