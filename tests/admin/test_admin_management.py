from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

from app.core.admin_audit import AdminAuditAction, AdminReason
from app.core.admin_auth import AdminActor
from app.core.admin_security import create_admin_session_token
from app.core.errors import AppError
from app.core.settings import settings
from app.db.session import get_db
from app.main import create_app
from app.models.admin_audit_event import AdminAuditEvent
from app.models.admin_session import AdminSession
from app.models.admin_user import AdminUser
from app.models.user import User
from app.services.admin import admins as admins_service


def _actor(admin: AdminUser) -> AdminActor:
    return AdminActor(
        user=admin,
        session_id=uuid4(),
        session_expires_at=datetime.now(UTC) + timedelta(hours=1),
    )


class _RateLimitRedis:
    async def incr(self, _: str) -> int:
        return 1

    async def expire(self, _: str, __: int) -> bool:
        return True


async def _session_token(db_session, admin: AdminUser) -> str:
    session_id = uuid4()
    token, expires_at = create_admin_session_token(admin_user_id=admin.id, session_id=session_id)
    db_session.add(
        AdminSession(
            id=session_id,
            admin_user_id=admin.id,
            expires_at=expires_at,
            user_agent="pytest",
        )
    )
    await db_session.flush()
    return token


async def _http_app(db_session):
    app = create_app()

    async def test_db():
        yield db_session

    app.dependency_overrides[get_db] = test_db
    return app


async def _no_notification(_: str) -> None:
    return None


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ("viewer", "support", "operator"))
async def test_non_owner_cannot_manage_admins_at_http_boundary(db_session, monkeypatch, role: str):
    monkeypatch.setattr(settings, "admin_enabled", True)
    admin = AdminUser(
        email=f"non-owner-{role}-{uuid4()}@example.test",
        name=role.title(),
        role=role,
    )
    db_session.add(admin)
    await db_session.flush()
    session_id = uuid4()
    token, expires_at = create_admin_session_token(admin_user_id=admin.id, session_id=session_id)
    db_session.add(
        AdminSession(
            id=session_id,
            admin_user_id=admin.id,
            expires_at=expires_at,
            user_agent="pytest",
        )
    )
    await db_session.flush()
    app = create_app()

    async def test_db():
        yield db_session

    app.dependency_overrides[get_db] = test_db
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            response = await client.get(
                "/admin/admins", headers={"Authorization": f"Bearer {token}"}
            )
        assert response.status_code == 403
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_owner_can_invite_admin_at_http_boundary(db_session, monkeypatch):
    monkeypatch.setattr(settings, "admin_enabled", True)
    monkeypatch.setattr("app.core.admin_auth.get_arq_pool", lambda: _RateLimitRedis())
    monkeypatch.setattr(admins_service, "notify", _no_notification)
    owner = AdminUser(email=f"http-owner-{uuid4()}@example.test", name="Owner", role="owner")
    db_session.add(owner)
    await db_session.flush()
    token = await _session_token(db_session, owner)
    app = await _http_app(db_session)
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            response = await client.post(
                "/admin/admins",
                headers={"Authorization": f"Bearer {token}"},
                json={
                    "email": "new-http-admin@example.com",
                    "role": "support",
                    "reason": "operations",
                },
            )
        assert response.status_code == 201
        assert response.json()["email"] == "new-http-admin@example.com"
        assert await db_session.scalar(select(func.count()).select_from(User)) == 0
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_non_owner_cannot_invite_admin_at_http_boundary(db_session, monkeypatch):
    monkeypatch.setattr(settings, "admin_enabled", True)
    admin = AdminUser(email=f"http-support-{uuid4()}@example.test", name="Support", role="support")
    db_session.add(admin)
    await db_session.flush()
    token = await _session_token(db_session, admin)
    app = await _http_app(db_session)
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            response = await client.post(
                "/admin/admins",
                headers={"Authorization": f"Bearer {token}"},
                json={
                    "email": "not-allowed@example.com",
                    "role": "viewer",
                    "reason": "operations",
                },
            )
        assert response.status_code == 403
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_owner_update_revokes_target_session_at_http_boundary(db_session, monkeypatch):
    monkeypatch.setattr(settings, "admin_enabled", True)
    monkeypatch.setattr("app.core.admin_auth.get_arq_pool", lambda: _RateLimitRedis())
    monkeypatch.setattr(admins_service, "notify", _no_notification)
    owner = AdminUser(email=f"http-update-owner-{uuid4()}@example.test", name="Owner", role="owner")
    target = AdminUser(
        email=f"http-update-target-{uuid4()}@example.test", name="Target", role="support"
    )
    db_session.add_all((owner, target))
    await db_session.flush()
    owner_token = await _session_token(db_session, owner)
    target_token = await _session_token(db_session, target)
    app = await _http_app(db_session)
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            response = await client.patch(
                f"/admin/admins/{target.id}",
                headers={"Authorization": f"Bearer {owner_token}"},
                json={"role": "operator", "reason": "operations"},
            )
            rejected = await client.get(
                "/admin/me", headers={"Authorization": f"Bearer {target_token}"}
            )
        assert response.status_code == 200
        assert response.json()["role"] == "operator"
        assert rejected.status_code == 401
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
@pytest.mark.parametrize("payload", ({"role": "operator"}, {"status": "disabled"}))
async def test_last_owner_update_returns_conflict_at_http_boundary(
    db_session, monkeypatch, payload
):
    monkeypatch.setattr(settings, "admin_enabled", True)
    monkeypatch.setattr("app.core.admin_auth.get_arq_pool", lambda: _RateLimitRedis())
    monkeypatch.setattr(admins_service, "notify", _no_notification)
    owner = AdminUser(email=f"http-last-owner-{uuid4()}@example.test", name="Owner", role="owner")
    db_session.add(owner)
    await db_session.flush()
    token = await _session_token(db_session, owner)
    app = await _http_app(db_session)
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            response = await client.patch(
                f"/admin/admins/{owner.id}",
                headers={"Authorization": f"Bearer {token}"},
                json={**payload, "reason": "operations"},
            )
        assert response.status_code == 409
        assert response.json()["error"]["code"] == "last_owner_required"
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_invite_creates_only_admin_identity_and_audit(db_session, monkeypatch):
    owner = AdminUser(email="owner-manage@example.test", name="Owner", role="owner")
    db_session.add(owner)
    await db_session.flush()

    async def notified(_: str) -> None:
        return None

    monkeypatch.setattr(admins_service, "notify", notified)
    invited = await admins_service.invite(
        db_session,
        actor=_actor(owner),
        email="  New.Admin@Example.Test ",
        name=None,
        role="support",
        reason=AdminReason.OPERATIONS,
        note=None,
        request_id="request-invite",
    )
    assert invited.email == "new.admin@example.test"
    assert invited.role == "support"
    assert await db_session.scalar(select(func.count()).select_from(User)) == 0
    event = await db_session.scalar(
        select(AdminAuditEvent).where(AdminAuditEvent.action == AdminAuditAction.ADMINS_INVITE)
    )
    assert event is not None
    assert event.target_id == str(invited.id)
    assert event.details == {"role": "support"}


@pytest.mark.asyncio
async def test_role_and_status_changes_revoke_sessions(db_session, monkeypatch):
    owner = AdminUser(email="owner-revoke@example.test", name="Owner", role="owner")
    target = AdminUser(email="target-revoke@example.test", name="Target", role="support")
    db_session.add_all((owner, target))
    await db_session.flush()
    session = AdminSession(
        admin_user_id=target.id,
        expires_at=datetime.now(UTC) + timedelta(hours=1),
        user_agent="pytest",
    )
    db_session.add(session)
    await db_session.flush()

    async def notified(_: str) -> None:
        return None

    monkeypatch.setattr(admins_service, "notify", notified)
    updated = await admins_service.update(
        db_session,
        actor=_actor(owner),
        admin_id=target.id,
        role="operator",
        status="disabled",
        reason=AdminReason.OPERATIONS,
        note="access review",
        request_id=None,
    )
    await db_session.refresh(session)
    assert (updated.role, updated.status) == ("operator", "disabled")
    assert session.revoked_at is not None
    event = await db_session.scalar(
        select(AdminAuditEvent).where(AdminAuditEvent.action == AdminAuditAction.ADMINS_UPDATE)
    )
    assert event is not None
    assert event.details == {
        "before": {"role": "support", "status": "active"},
        "after": {"role": "operator", "status": "disabled"},
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("role,status", [("operator", None), (None, "disabled")])
async def test_final_active_owner_cannot_be_demoted_or_disabled(
    db_session, monkeypatch, role, status
):
    owner = AdminUser(email=f"last-owner-{role}-{status}@example.test", name="Owner", role="owner")
    db_session.add(owner)
    await db_session.flush()

    async def notified(_: str) -> None:
        return None

    monkeypatch.setattr(admins_service, "notify", notified)
    with pytest.raises(AppError, match="last active owner"):
        await admins_service.update(
            db_session,
            actor=_actor(owner),
            admin_id=owner.id,
            role=role,
            status=status,
            reason=AdminReason.OPERATIONS,
            note=None,
            request_id=None,
        )


@pytest.mark.asyncio
async def test_admin_list_pages_newest_first_without_repeats(db_session):
    now = datetime.now(UTC)
    for age in range(3):
        db_session.add(
            AdminUser(
                email=f"page-{age}@example.test",
                name="Page",
                role="viewer",
                created_at=now - timedelta(minutes=age),
            )
        )
    await db_session.flush()

    first = await admins_service.list_admins(db_session, cursor=None, limit=2)
    second = await admins_service.list_admins(db_session, cursor=first.next_cursor, limit=2)

    emails = [item.email for item in (*first.items, *second.items)]
    assert emails == [f"page-{age}@example.test" for age in range(3)]
    assert first.next_cursor is not None and second.next_cursor is None
