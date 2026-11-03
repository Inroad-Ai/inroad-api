"""The public deployment must not expose any admin route metadata."""

from __future__ import annotations

from uuid import UUID, uuid4

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.admin_security import create_admin_session_token
from app.core.settings import settings
from app.db.session import get_db
from app.main import create_app
from app.models.admin_session import AdminSession
from app.models.admin_user import AdminUser
from app.models.user import User

ADMIN_PATHS = (
    "/admin/auth/google/start",
    "/admin/auth/google/callback",
    "/admin/auth/exchange",
    "/admin/auth/logout",
    "/admin/me",
    "/admin/users",
    "/admin/runs",
    "/admin/failures",
    "/admin/audit",
    "/admin/stats/overview",
    "/admin/stats/timeseries",
    "/admin/stats/funnel",
    "/admin/llm/usage",
)

_PHASE_ONE_READ_PATHS = (
    "/admin/users",
    "/admin/users/{user_id}",
    "/admin/users/{user_id}/profile",
    "/admin/users/{user_id}/companies",
    "/admin/users/{user_id}/people",
    "/admin/users/{user_id}/outreach",
    "/admin/users/{user_id}/runs",
    "/admin/users/{user_id}/connections",
    "/admin/users/{user_id}/llm",
    "/admin/users/{user_id}/notifications",
    "/admin/runs",
    "/admin/failures",
    "/admin/audit",
)
_ADMIN_ROLES = ("viewer", "support", "operator", "owner")


def _registered_paths(routes: object) -> set[str]:
    paths: set[str] = set()
    for route in routes:  # type: ignore[union-attr]
        path = getattr(route, "path", None)
        if isinstance(path, str):
            paths.add(path)
        nested = getattr(route, "routes", None)
        if nested is not None:
            paths.update(_registered_paths(nested))
    return paths


def test_disabled_admin_feature_exposes_no_admin_route_or_openapi_path(monkeypatch):
    monkeypatch.setattr(settings, "admin_enabled", False)
    public_app = create_app()

    assert not any(path.startswith("/admin") for path in public_app.openapi()["paths"])
    assert not any(path.startswith("/admin") for path in _registered_paths(public_app.routes))


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ADMIN_PATHS)
async def test_every_phase_zero_admin_path_returns_404_when_disabled(monkeypatch, path: str):
    monkeypatch.setattr(settings, "admin_enabled", False)
    public_app = create_app()

    assert path not in public_app.openapi()["paths"]
    assert path not in _registered_paths(public_app.routes)
    async with AsyncClient(
        transport=ASGITransport(app=public_app), base_url="http://testserver"
    ) as client:
        response = await client.get(path)
    assert response.status_code == 404


@pytest.mark.asyncio
async def test_admin_cors_uses_the_validated_admin_app_url(monkeypatch):
    monkeypatch.setattr(settings, "admin_enabled", True)
    monkeypatch.setattr(settings, "admin_app_url", "http://127.0.0.1:3001")
    admin_app = create_app()

    async with AsyncClient(
        transport=ASGITransport(app=admin_app), base_url="http://testserver"
    ) as client:
        response = await client.options(
            "/admin/me",
            headers={
                "Origin": "http://127.0.0.1:3001",
                "Access-Control-Request-Method": "GET",
            },
        )
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "http://127.0.0.1:3001"


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ("/admin/users", "/admin/runs", "/admin/failures", "/admin/audit"))
async def test_phase_one_routes_reject_missing_admin_credentials(
    monkeypatch, db_session, path: str
):
    """Exercise the FastAPI authentication dependency boundary."""
    monkeypatch.setattr(settings, "admin_enabled", True)
    app = create_app()

    async def test_db():
        yield db_session

    app.dependency_overrides[get_db] = test_db
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            response = await client.get(path)
        assert response.status_code == 401
        assert response.json()["error"]["code"] == "invalid_admin_session"
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path",
    ("/admin/stats/overview", "/admin/stats/timeseries", "/admin/stats/funnel", "/admin/llm/usage"),
)
async def test_phase_two_stats_routes_reject_missing_admin_credentials(
    monkeypatch, db_session, path: str
):
    monkeypatch.setattr(settings, "admin_enabled", True)
    app = create_app()

    async def test_db():
        yield db_session

    app.dependency_overrides[get_db] = test_db
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            response = await client.get(path)
        assert response.status_code == 401
        assert response.json()["error"]["code"] == "invalid_admin_session"
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path",
    ("/admin/stats/overview", "/admin/stats/timeseries", "/admin/stats/funnel", "/admin/llm/usage"),
)
async def test_phase_two_stats_routes_allow_viewers_at_http_boundary(
    monkeypatch, db_session, path: str
):
    monkeypatch.setattr(settings, "admin_enabled", True)
    admin = AdminUser(email="viewer@example.test", name="Viewer", role="viewer", status="active")
    db_session.add(admin)
    await db_session.flush()
    session_id = uuid4()
    token, expires_at = create_admin_session_token(admin_user_id=admin.id, session_id=session_id)
    db_session.add(
        AdminSession(
            id=session_id,
            admin_user_id=admin.id,
            expires_at=expires_at,
            user_agent="test",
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
            response = await client.get(path, headers={"Authorization": f"Bearer {token}"})
        assert response.status_code == 200
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("path", "params"),
    (
        ("/admin/stats/overview", {"range": "365d"}),
        ("/admin/stats/timeseries", {"metric": "everything"}),
        ("/admin/stats/timeseries", {"bucket": "month"}),
        ("/admin/stats/funnel", {"range": "yesterday"}),
        ("/admin/llm/usage", {"range": "yesterday"}),
    ),
)
async def test_phase_two_stats_routes_reject_values_outside_the_fixed_contract(
    monkeypatch, db_session, path: str, params: dict[str, str]
):
    monkeypatch.setattr(settings, "admin_enabled", True)
    token, _ = await _token_for_role(db_session, role="viewer")
    app = create_app()

    async def test_db():
        yield db_session

    app.dependency_overrides[get_db] = test_db
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            response = await client.get(
                path,
                params=params,
                headers={"Authorization": f"Bearer {token}"},
            )
        assert response.status_code == 422
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "role,expected",
    (("viewer", 403), ("support", 200), ("operator", 200), ("owner", 200)),
)
async def test_pii_reveal_route_enforces_role_at_http_boundary(
    monkeypatch, db_session, role: str, expected: int
):
    monkeypatch.setattr(settings, "admin_enabled", True)

    class RateLimitRedis:
        async def incr(self, _key: str) -> int:
            return 1

        async def expire(self, _key: str, _seconds: int) -> bool:
            return True

    monkeypatch.setattr("app.core.admin_auth.get_arq_pool", lambda: RateLimitRedis())
    admin = AdminUser(email=f"{role}@example.test", name=role.title(), role=role, status="active")
    user = User(email="user@example.test")
    db_session.add_all((admin, user))
    await db_session.flush()
    session_id = uuid4()
    token, expires_at = create_admin_session_token(admin_user_id=admin.id, session_id=session_id)
    db_session.add(
        AdminSession(
            id=session_id,
            admin_user_id=admin.id,
            expires_at=expires_at,
            user_agent="test",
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
            response = await client.post(
                f"/admin/users/{user.id}/reveal",
                headers={"Authorization": f"Bearer {token}"},
                json={"field": "email", "reason": "support_request"},
            )
        assert response.status_code == expected
    finally:
        app.dependency_overrides.clear()


async def _token_for_role(db_session, *, role: str) -> tuple[str, UUID]:
    admin = AdminUser(
        email=f"{role}-{uuid4()}@example.test",
        name=role.title(),
        role=role,
        status="active",
    )
    user = User(email=f"user-{uuid4()}@example.test")
    db_session.add_all((admin, user))
    await db_session.flush()
    session_id = uuid4()
    token, expires_at = create_admin_session_token(admin_user_id=admin.id, session_id=session_id)
    db_session.add(
        AdminSession(
            id=session_id,
            admin_user_id=admin.id,
            expires_at=expires_at,
            user_agent="test",
        )
    )
    await db_session.flush()
    return token, user.id


@pytest.mark.asyncio
@pytest.mark.parametrize("role", _ADMIN_ROLES)
@pytest.mark.parametrize("path_template", _PHASE_ONE_READ_PATHS)
async def test_phase_one_read_routes_allow_each_authorized_role_at_http_boundary(
    monkeypatch, db_session, role: str, path_template: str
):
    monkeypatch.setattr(settings, "admin_enabled", True)
    token, user_id = await _token_for_role(db_session, role=role)
    app = create_app()

    async def test_db():
        yield db_session

    app.dependency_overrides[get_db] = test_db
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            response = await client.get(
                path_template.format(user_id=user_id),
                headers={"Authorization": f"Bearer {token}"},
            )
        assert response.status_code == 200
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ("/admin/users", "/admin/runs", "/admin/failures", "/admin/audit"))
async def test_phase_one_rejects_invalid_cursor_at_http_boundary(
    monkeypatch, db_session, path: str
):
    monkeypatch.setattr(settings, "admin_enabled", True)
    token, _ = await _token_for_role(db_session, role="viewer")
    app = create_app()

    async def test_db():
        yield db_session

    app.dependency_overrides[get_db] = test_db
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            response = await client.get(
                path,
                params={"cursor": "not-an-admin-cursor"},
                headers={"Authorization": f"Bearer {token}"},
            )
        assert response.status_code == 422
        assert response.json()["error"]["code"] == "invalid_cursor"
    finally:
        app.dependency_overrides.clear()
