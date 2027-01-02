from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from httpx import ASGITransport, AsyncClient

from app.admin_panel import access, routes, users
from app.core import admin_auth
from app.core.admin_auth import AdminActor
from app.core.admin_permissions import AdminPermission
from app.core.errors import AppError
from app.db.session import get_db
from app.models.admin_user import AdminUser
from app.models.user import User


@pytest.fixture
def email_api(monkeypatch):
    user = User(
        id=uuid4(),
        email="person@example.com",
        created_at=datetime.now(UTC),
        email_verified_at=None,
        disabled_at=None,
    )
    for name, value in {
        "search_users": [user],
        "active_goal_counts": {},
        "last_run_at": {},
        "get_user": user,
        "get_profile": None,
        "list_goals": [],
        "latest_success": None,
        "latest_failure": None,
        "active_pause": None,
    }.items():
        monkeypatch.setattr(users.panel_db, name, AsyncMock(return_value=value))
    audit = AsyncMock(return_value=uuid4())
    monkeypatch.setattr(routes, "audit", audit)
    monkeypatch.setattr(admin_auth, "_record_denied", AsyncMock())
    db = SimpleNamespace(commit=AsyncMock())
    app = FastAPI()
    app.include_router(routes.router)

    @app.exception_handler(AppError)
    async def error_handler(request, error):
        return JSONResponse({"error": {"code": error.code}}, status_code=error.status_code)

    async def test_db():
        yield db

    app.dependency_overrides[get_db] = test_db

    def as_role(role):
        actor = AdminActor(
            user=AdminUser(id=uuid4(), email="staff@example.com", name="Staff", role=role),
            session_id=uuid4(),
            session_expires_at=datetime.now(UTC) + timedelta(hours=1),
        )
        app.dependency_overrides[admin_auth.require_admin] = lambda: actor

    return app, user, audit, db, as_role


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["support", "operator", "owner"])
async def test_authorized_email_is_visible_and_audited_without_pii_in_audit(email_api, role):
    app, user, audit, _, as_role = email_api
    as_role(role)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        listing = await client.get("/admin/panel/users")
        detail = await client.get(f"/admin/panel/users/{user.id}")
    assert listing.status_code == detail.status_code == 200
    assert listing.json()["items"][0]["email"] == user.email
    assert listing.json()["items"][0]["email_masked"] == "p*****@example.com"
    assert detail.json()["email"] == user.email
    assert listing.headers["cache-control"] == detail.headers["cache-control"] == "no-store"
    events = [call.kwargs for call in audit.await_args_list]
    assert events[0]["details"]["user_ids"] == [str(user.id)]
    assert events[1]["target_user_id"] == user.id
    assert all(event["details"]["identity_fields"] == ["email"] for event in events)
    assert user.email not in str(events)


@pytest.mark.asyncio
async def test_viewer_cannot_read_account_identity(email_api):
    app, user, audit, _, as_role = email_api
    as_role("viewer")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        for path in ["/admin/panel/users", f"/admin/panel/users/{user.id}"]:
            response = await client.get(path)
            assert response.status_code == 403
            assert user.email not in response.text
    audit.assert_not_awaited()


@pytest.mark.asyncio
async def test_email_permission_is_rechecked_and_masked_fallback_remains(email_api, monkeypatch):
    app, user, audit, _, as_role = email_api
    as_role("support")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get("/admin/panel/users")).json()["items"][0]["email"] == user.email
        original = access.has_permission
        monkeypatch.setattr(
            access,
            "has_permission",
            lambda role, permission: (
                permission != AdminPermission.USERS_REVEAL_PII and original(role, permission)
            ),
        )
        listing = await client.get("/admin/panel/users")
        detail = await client.get(f"/admin/panel/users/{user.id}")
    assert listing.json()["items"][0]["email"] is None
    assert listing.json()["items"][0]["email_masked"] == "p*****@example.com"
    assert detail.json()["email"] is None
    assert audit.await_args_list[-1].kwargs["details"]["identity_fields"] == []


@pytest.mark.asyncio
async def test_service_defaults_do_not_reveal_email_and_allow_missing_identity(email_api):
    _, user, _, db, _ = email_api
    page = await users.search(db, q="", allow_email=True, cursor=None, limit=25)
    assert page.items[0].email is None
    assert (await users.summary(db, user.id)).email is None
    user.email = None
    page = await users.search(
        db,
        q="",
        allow_email=True,
        cursor=None,
        limit=25,
        reveal_email=True,
    )
    assert page.items[0].email is None
    assert page.items[0].email_masked is None
