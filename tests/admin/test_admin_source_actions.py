from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import select

from app.core.admin_audit import AdminAuditAction, AdminReason
from app.core.admin_auth import AdminActor
from app.core.errors import AppError
from app.models.admin_audit_event import AdminAuditEvent
from app.models.admin_user import AdminUser
from app.schemas.admin.sourcing import AdminSourceActionIn
from app.services.admin.service_client import AdminPeerClient
from app.services.admin.source_actions import run_source_action


async def _signer(**_: str) -> str:
    return "token"


def _peer(handler) -> AdminPeerClient:
    return AdminPeerClient(
        base_url="http://sourcing.internal",
        audience="inroad-sourcing",
        transport=httpx.MockTransport(handler),
        signer=_signer,
    )


async def _actor(db_session) -> AdminActor:
    admin = AdminUser(email=f"source-{uuid4()}@example.test", name="Operator", role="operator")
    db_session.add(admin)
    await db_session.flush()
    return AdminActor(
        user=admin,
        session_id=uuid4(),
        session_expires_at=datetime.now(UTC) + timedelta(hours=1),
    )


async def _events(db_session, source_id) -> list[AdminAuditEvent]:
    return list(
        await db_session.scalars(
            select(AdminAuditEvent).where(AdminAuditEvent.target_id == str(source_id))
        )
    )


@pytest.mark.asyncio
async def test_source_action_is_audited_before_sourcing_is_called(db_session):
    source_id = uuid4()
    actor = await _actor(db_session)
    seen: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        assert [event.outcome for event in await _events(db_session, source_id)] == ["succeeded"]
        return httpx.Response(200, json={"id": str(source_id)})

    await run_source_action(
        db_session,
        actor=actor,
        source_id=source_id,
        action=AdminAuditAction.SOURCING_PAUSE_SOURCE,
        operation="pause",
        body=AdminSourceActionIn(reason=AdminReason.OPERATIONS, confirm="source-key"),
        request_id="request-source",
        peer_client=_peer(handler),
    )

    assert seen[0].url.path == f"/internal/admin/sources/{source_id}/pause"
    assert seen[0].headers["Inroad-Admin-Actor"] == str(actor.user.id)
    assert seen[0].headers["Inroad-Admin-Reason"] == "operations"


@pytest.mark.asyncio
async def test_refused_source_action_leaves_a_failed_audit_event(db_session):
    source_id = uuid4()
    actor = await _actor(db_session)

    with pytest.raises(AppError):
        await run_source_action(
            db_session,
            actor=actor,
            source_id=source_id,
            action=AdminAuditAction.SOURCING_TRIGGER_SCAN,
            operation="scan",
            body=AdminSourceActionIn(reason=AdminReason.OPERATIONS),
            request_id="request-source-failed",
            peer_client=_peer(lambda _: httpx.Response(503)),
        )

    assert sorted(event.outcome for event in await _events(db_session, source_id)) == [
        "failed",
        "succeeded",
    ]
