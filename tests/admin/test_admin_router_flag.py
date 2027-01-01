"""The public deployment must not expose any admin route metadata."""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.settings import settings
from app.db.session import get_db
from app.main import create_app

ADMIN_PATHS = (
    "/admin/auth/google/start",
    "/admin/auth/google/callback",
    "/admin/auth/exchange",
    "/admin/auth/logout",
    "/admin/me",
    "/admin/agent-observability/people",
    "/admin/agent-observability/threads",
    "/admin/agent-observability/failures",
    "/admin/agent-observability/usage",
    "/admin/panel/users",
    "/admin/panel/audit",
)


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
async def test_every_admin_path_returns_404_when_disabled(monkeypatch, path: str):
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
@pytest.mark.parametrize(
    "path",
    (
        "/admin/me",
        "/admin/agent-observability/people",
        "/admin/agent-observability/failures",
        "/admin/agent-observability/usage",
        "/admin/panel/overview",
        "/admin/panel/users",
        "/admin/panel/staff",
    ),
)
async def test_admin_routes_reject_missing_admin_credentials(monkeypatch, db_session, path: str):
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
