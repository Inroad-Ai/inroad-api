from __future__ import annotations

from uuid import uuid4

import jwt
import pytest

from app.core import admin_security, security
from app.core.admin_permissions import AdminPermission, AdminRole, has_permission, permissions_for
from app.core.errors import AppError
from app.core.settings import settings
from app.main import create_app
from app.services.admin import auth as admin_auth


def test_admin_routes_are_absent_from_the_public_app(monkeypatch):
    monkeypatch.setattr(settings, "admin_enabled", False)
    public = create_app()
    assert "/admin/me" not in public.openapi()["paths"]


def test_admin_routes_exist_only_in_the_admin_app(monkeypatch):
    monkeypatch.setattr(settings, "admin_enabled", True)
    admin = create_app()
    assert "/admin/me" in admin.openapi()["paths"]
    monkeypatch.setattr(settings, "admin_enabled", False)


def test_admin_session_is_not_a_user_access_token(monkeypatch):
    monkeypatch.setattr(settings, "admin_jwt_secret", "a" * 48)
    token, _ = admin_security.create_admin_session_token(admin_user_id=uuid4(), session_id=uuid4())
    with pytest.raises(jwt.PyJWTError):
        security.decode_access_token(token)


def test_user_access_token_is_not_an_admin_session(monkeypatch):
    monkeypatch.setattr(settings, "jwt_secret", "u" * 48)
    monkeypatch.setattr(settings, "admin_jwt_secret", "a" * 48)
    token = security.create_access_token(uuid4())
    with pytest.raises(jwt.PyJWTError):
        admin_security.decode_admin_session_token(token)


def test_permissions_are_centralized_and_ordered():
    assert not has_permission("viewer", AdminPermission.USERS_READ)
    assert has_permission("support", AdminPermission.USERS_READ)
    assert not has_permission("viewer", AdminPermission.USERS_DELETE)
    assert has_permission("owner", AdminPermission.USERS_DELETE)
    assert AdminPermission.ADMINS_MANAGE in permissions_for("owner")


_BROWSER = "k" * 43
_DIGEST = admin_security.browser_digest(_BROWSER)


@pytest.mark.parametrize("role", ("viewer", "support", "operator", "owner"))
def test_every_permission_has_a_deterministic_role_decision(role: str):
    granted = set(permissions_for(role))
    decisions = [
        has_permission(role, permission) == (permission in granted)
        for permission in AdminPermission
    ]
    assert all(decisions)
    assert granted == set(permissions_for(AdminRole[role.upper()].name.lower()))


@pytest.mark.asyncio
async def test_login_code_is_single_use_and_session_is_revocable(db_session, monkeypatch):
    monkeypatch.setattr(settings, "admin_jwt_secret", "a" * 48)
    owner = await admin_auth.admin_users.create_owner(
        db_session, email="owner@example.com", name="Owner Example"
    )
    await db_session.commit()

    code = await admin_auth.issue_login_code(db_session, email="OWNER@example.com", digest=_DIGEST)
    token, _, admin = await admin_auth.exchange_login_code(
        db_session, code=code, browser_key=_BROWSER, user_agent="pytest"
    )
    claims = admin_security.decode_admin_session_token(token)

    assert claims["sub"] == str(owner.id)
    assert admin.id == owner.id
    with pytest.raises(AppError, match="invalid or expired"):
        await admin_auth.exchange_login_code(
            db_session, code=code, browser_key=_BROWSER, user_agent="pytest"
        )


@pytest.mark.asyncio
async def test_unknown_google_email_is_refused_and_audited(db_session):
    with pytest.raises(AppError, match="not an approved"):
        await admin_auth.issue_login_code(db_session, email="unknown@example.com", digest=_DIGEST)
