"""Opt-in, privacy-preserving Phase 6 observability helpers.

No telemetry client is configured without deployment credentials. Error
reporting deliberately has zero tracing/profiling and strips request data.
Product analytics sends only a stable user id and a fixed event name.
"""

from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

import sentry_sdk
from posthog import Posthog

from app.core.settings import settings

logger = logging.getLogger(__name__)
_posthog_client: Posthog | None = None


def _scrub_sentry_event(event: dict[str, Any], _hint: dict[str, Any]) -> dict[str, Any]:
    """Remove request and user data before an error leaves this service."""
    event.pop("request", None)
    event.pop("user", None)
    return event


def init_observability() -> None:
    """Configure error-only Sentry and the optional server analytics client."""
    global _posthog_client
    sentry_dsn = settings.sentry_dsn.get_secret_value()
    if sentry_dsn:
        sentry_sdk.init(
            dsn=sentry_dsn,
            environment=settings.env,
            send_default_pii=False,
            traces_sample_rate=0.0,
            profiles_sample_rate=0.0,
            include_local_variables=False,
            before_send=_scrub_sentry_event,
        )
        sentry_sdk.set_tag("service", "inroad-api")

    api_key = settings.posthog_project_api_key.get_secret_value()
    if api_key:
        _posthog_client = Posthog(api_key, host=settings.posthog_host)


def capture_product_event(*, user_id: UUID, event: str) -> None:
    """Best-effort fixed product event with no properties or customer data."""
    if _posthog_client is None:
        return
    try:
        _posthog_client.capture(distinct_id=str(user_id), event=event, properties={})
    except Exception:
        # Analytics must never change a successful product action.
        logger.warning("product_analytics_capture_failed", exc_info=True)


def capture_exception(exc: BaseException) -> None:
    """Report an unhandled exception only when Sentry has been configured."""
    if settings.sentry_dsn.get_secret_value():
        sentry_sdk.capture_exception(exc)
