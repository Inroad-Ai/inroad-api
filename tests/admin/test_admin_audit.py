from __future__ import annotations

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.core.admin_audit import AdminAuditAction, AdminAuditOutcome
from app.db.admin import audit_events
from app.models.admin_audit_event import AdminAuditEvent


@pytest.mark.asyncio
async def test_refused_login_audit_event_is_persisted(db_session):
    event = await audit_events.record(
        db_session,
        action=AdminAuditAction.LOGIN_REFUSED,
        outcome=AdminAuditOutcome.REFUSED,
        details={"source": "google"},
    )
    await db_session.commit()
    persisted = await db_session.scalar(
        select(AdminAuditEvent).where(AdminAuditEvent.id == event.id)
    )
    assert persisted is not None
    assert persisted.outcome == "refused"
    assert persisted.admin_user_id is None


@pytest.mark.asyncio
async def test_audit_event_rejects_missing_actor_except_refused(db_session):
    with pytest.raises(IntegrityError):
        await audit_events.record(db_session, action=AdminAuditAction.LOGIN_SUCCEEDED)


@pytest.mark.asyncio
async def test_audit_event_rejects_untyped_values(db_session):
    with pytest.raises(ValueError, match="AdminAuditAction"):
        await audit_events.record(db_session, action="admin.login_succeeded")  # type: ignore[arg-type]
