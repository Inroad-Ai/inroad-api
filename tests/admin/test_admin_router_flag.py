"""The public deployment must not expose any admin route metadata."""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.settings import settings
from app.main import create_app

ADMIN_PATHS = (
    "/admin/auth/google/start",
    "/admin/auth/google/callback",
    "/admin/auth/exchange",
    "/admin/auth/logout",
    "/admin/me",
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
