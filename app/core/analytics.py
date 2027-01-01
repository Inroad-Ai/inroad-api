"""Product analytics: small events about what people do, sent to PostHog in the US.

Off unless INROAD_POSTHOG_ENABLED is true and a project key is set. Only the
events and labels listed here can be sent, and every label has a fixed set of
values. Names, emails, titles and message text have no label to travel in, so they
cannot leave by mistake.

Call `capture` after the change is saved. It queues the event and returns; it
never raises, so analytics cannot break the work it describes."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from contextvars import ContextVar
from enum import StrEnum
from typing import Any
from uuid import UUID, uuid4

from posthog import AsyncPosthog

from app.core.settings import settings

logger = logging.getLogger(__name__)

# With PostHog unreachable, sending what is queued would otherwise hold up a deploy.
SHUTDOWN_TIMEOUT_SECONDS = 5.0


class Source(StrEnum):
    """Who did it: the person, or an AI agent acting for them."""

    user = "user"
    agent = "agent"


class Event(StrEnum):
    signed_up = "signed_up"
    email_verified = "email_verified"
    logged_in = "logged_in"
    account_deleted = "account_deleted"
    onboarding_started = "onboarding_started"
    onboarding_completed = "onboarding_completed"
    profile_updated = "profile_updated"
    resume_uploaded = "resume_uploaded"
    goal_created = "goal_created"
    goal_status_changed = "goal_status_changed"


LabelCheck = Callable[[Any], bool]


def _one_of(*values: str) -> LabelCheck:
    allowed = frozenset(values)
    return lambda value: isinstance(value, str) and value in allowed


# core/ imports no feature code, so these repeat values defined elsewhere.
# tests/test_analytics.py fails when the two drift apart.
_JOURNEY = _one_of("job_seeker", "founder", "explore", "meet_people", "general")
_METHOD = _one_of("password", "google")

LABELS: dict[Event, dict[str, LabelCheck]] = {
    Event.signed_up: {"method": _METHOD},
    Event.email_verified: {"method": _METHOD},
    Event.logged_in: {"method": _METHOD},
    Event.account_deleted: {},
    Event.onboarding_started: {},
    Event.onboarding_completed: {"journey": _JOURNEY},
    Event.profile_updated: {},
    Event.resume_uploaded: {},
    Event.goal_created: {"journey": _JOURNEY},
    Event.goal_status_changed: {
        "journey": _JOURNEY,
        "status": _one_of("active", "paused", "done"),
    },
}

_client: AsyncPosthog | None = None
_source: ContextVar[Source] = ContextVar("analytics_source", default=Source.user)


def startup_analytics() -> None:
    """Call it inside the running event loop."""
    global _client
    if not settings.posthog_enabled:
        return
    if not settings.posthog_project_key.strip():
        logger.warning("analytics is on but INROAD_POSTHOG_PROJECT_KEY is empty; nothing is sent")
        return
    _client = AsyncPosthog(
        settings.posthog_project_key,
        host=settings.posthog_host,
        on_error=_log_upload_error,
    )


async def shutdown_analytics() -> None:
    """Sends what is still queued, for a few seconds at most."""
    global _client
    client, _client = _client, None
    if client is None:
        return
    try:
        await asyncio.wait_for(client.shutdown(), SHUTDOWN_TIMEOUT_SECONDS)
    except Exception as exc:  # noqa: BLE001 - losing events must not fail a shutdown
        logger.warning("analytics did not shut down cleanly: %s", type(exc).__name__)


async def mark_agent_request() -> None:
    """Route dependency for calls from inroad-agents. Async on purpose: FastAPI
    runs a sync one in a thread, where the value would be lost."""
    _source.set(Source.agent)


def capture(event: Event, *, user_id: UUID | None, **labels: Any) -> None:
    """Queues one event.

    `user_id` is None only for `account_deleted`: naming the person there would
    start a new record for someone who asked to be forgotten."""
    client = _client
    if client is None:
        return
    refused = _refused(event, labels)
    # The label's name only: a refused value may be the private text this keeps in.
    if refused:
        logger.error("analytics event %s dropped: label %s not allowed", event, refused)
        return
    if (user_id is None) != (event is Event.account_deleted):
        logger.error("analytics event %s dropped: wrong use of user_id", event)
        return
    try:
        client.capture(
            event.value,
            distinct_id=str(user_id or uuid4()),
            properties={
                **labels,
                "source": _source.get().value,
                "environment": settings.env.lower(),
            },
            options={"process_person_profile": user_id is not None},
        )
    except Exception as exc:  # noqa: BLE001 - analytics must never break the caller
        logger.warning("analytics event %s not queued: %s", event, type(exc).__name__)


def _refused(event: Event, labels: dict[str, Any]) -> str | None:
    allowed = LABELS[event]
    for name, value in labels.items():
        check = allowed.get(name)
        if check is None or not check(value):
            return name
    return None


def _log_upload_error(error: Exception, batch: Any) -> None:
    # Not the error's text: it can quote the request.
    logger.warning("analytics upload failed: %s", type(error).__name__)
