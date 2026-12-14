from __future__ import annotations

from app.core.inbound_auth.service_auth import ServiceScope, require_service_caller
from app.core.settings import settings


def agents_caller(scope: ServiceScope):  # type: ignore[no-untyped-def]
    """inroad-agents authenticated for `scope`; the allow-list is read per request."""
    return require_service_caller(scope, lambda: settings.agents_callers)
