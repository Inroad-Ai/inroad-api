"""Permission policy tests for every protected Phase 0 admin route."""

from __future__ import annotations

from fastapi.routing import APIRoute

from app.core.admin_auth import require_admin
from app.core.admin_permissions import MIN_ROLE, AdminPermission, AdminRole, has_permission
from app.routers.admin import build_admin_router


def _declared_permission(route: APIRoute) -> AdminPermission | None:
    for dependency in route.dependant.dependencies:
        permission = getattr(dependency.call, "admin_permission", None)
        if isinstance(permission, AdminPermission):
            return permission
    return None


def _api_routes(routes: object) -> list[APIRoute]:
    """Walk FastAPI router mounts as well as top-level routes."""
    found: list[APIRoute] = []
    for route in routes:  # type: ignore[union-attr]
        if isinstance(route, APIRoute):
            found.append(route)
        nested_router = getattr(route, "original_router", None)
        nested = getattr(nested_router, "routes", None)
        if nested is None:
            nested = getattr(route, "routes", None)
        if nested is not None:
            found.extend(_api_routes(nested))
    return found


def test_every_permission_has_exactly_one_minimum_role() -> None:
    assert set(MIN_ROLE) == set(AdminPermission)
    for permission, minimum_role in MIN_ROLE.items():
        for role in AdminRole:
            assert has_permission(role.name.lower(), permission) is (role >= minimum_role)


def test_every_protected_admin_route_declares_a_central_permission() -> None:
    protected_routes = [
        route
        for route in _api_routes(build_admin_router().routes)
        if isinstance(route, APIRoute)
        and route.path.startswith("/admin/")
        and not route.path.startswith("/admin/auth/")
    ]

    assert protected_routes
    auth_only_paths = {"/admin/me"}
    missing = [
        route.path
        for route in protected_routes
        if route.path not in auth_only_paths and _declared_permission(route) is None
    ]
    assert missing == []

    me_route = next(route for route in protected_routes if route.path == "/admin/me")
    assert any(dependency.call is require_admin for dependency in me_route.dependant.dependencies)
