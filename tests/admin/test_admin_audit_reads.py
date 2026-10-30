from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from app.core.admin_audit import AdminAuditAction
from app.core.admin_auth import AdminActor
from app.db.admin import audit_events
from app.models.admin_user import AdminUser
from app.services.admin import audit as audit_service


def _actor(admin: AdminUser) -> AdminActor:
    return AdminActor(
        user=admin,
        session_id=uuid4(),
        session_expires_at=datetime.now(UTC) + timedelta(hours=1),
    )


@pytest.mark.asyncio
async def test_non_owner_audit_view_is_scoped_to_their_own_events(db_session):
    viewer = AdminUser(email="viewer@example.test", name="Viewer", role="viewer", status="active")
    owner = AdminUser(email="owner@example.test", name="Owner", role="owner", status="active")
    db_session.add_all((viewer, owner))
    await db_session.flush()
    await audit_events.record(
        db_session, action=AdminAuditAction.LOGIN_SUCCEEDED, admin_user_id=viewer.id
    )
    await audit_events.record(
        db_session, action=AdminAuditAction.LOGIN_SUCCEEDED, admin_user_id=owner.id
    )
    await db_session.commit()

    page = await audit_service.list_audit_events(
        db_session,
        actor=_actor(viewer),
        request_id="request-audit",
        admin_user_id=owner.id,
        action=None,
        target_user_id=None,
        cursor=None,
        limit=25,
    )

    assert page.items
    assert {row.admin_user_id for row in page.items} == {viewer.id}


@pytest.mark.asyncio
async def test_owner_can_filter_the_complete_audit_trail(db_session):
    viewer = AdminUser(email="viewer@example.test", name="Viewer", role="viewer", status="active")
    owner = AdminUser(email="owner@example.test", name="Owner", role="owner", status="active")
    db_session.add_all((viewer, owner))
    await db_session.flush()
    await audit_events.record(
        db_session, action=AdminAuditAction.LOGIN_SUCCEEDED, admin_user_id=viewer.id
    )
    await audit_events.record(
        db_session, action=AdminAuditAction.LOGIN_SUCCEEDED, admin_user_id=owner.id
    )
    await db_session.commit()

    page = await audit_service.list_audit_events(
        db_session,
        actor=_actor(owner),
        request_id="request-audit-owner",
        admin_user_id=viewer.id,
        action=None,
        target_user_id=None,
        cursor=None,
        limit=25,
    )

    assert page.items
    assert {row.admin_user_id for row in page.items} == {viewer.id}
