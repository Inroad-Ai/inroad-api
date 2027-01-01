"""Product analytics: small events about what people do, sent to PostHog in the US.

Off unless INROAD_POSTHOG_ENABLED is true and a project key is set. Only the
events and labels listed here can be sent, and every label has a fixed set of
values or is a number, a flag or a short code. Names, emails, titles, message
text and search words have no label to travel in, so they cannot leave by mistake.

Call `capture` after the change is saved. It queues the event and returns; it
never raises, so analytics cannot break the work it describes."""

from __future__ import annotations

import asyncio
import logging
import re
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
    """Who did it: the person, an AI agent acting for them, or a background job."""

    user = "user"
    agent = "agent"
    system = "system"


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
    search_started = "search_started"
    search_finished = "search_finished"
    draft_created = "draft_created"
    message_scheduled = "message_scheduled"
    message_sent = "message_sent"
    reply_received = "reply_received"
    email_bounced = "email_bounced"
    stage_changed = "stage_changed"
    match_rated = "match_rated"
    item_saved = "item_saved"
    meeting_saved = "meeting_saved"
    resume_tailoring_started = "resume_tailoring_started"
    product_created = "product_created"
    deal_result_saved = "deal_result_saved"
    introduction_written = "introduction_written"
    industry_requested = "industry_requested"
    assistant_message_sent = "assistant_message_sent"
    project_created = "project_created"
    notification_action_taken = "notification_action_taken"
    account_connected = "account_connected"


LabelCheck = Callable[[Any], bool]


def _one_of(*values: str) -> LabelCheck:
    allowed = frozenset(values)
    return lambda value: isinstance(value, str) and value in allowed


def _count(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _flag(value: Any) -> bool:
    return isinstance(value, bool)


_CODE = re.compile(r"[a-z][a-z0-9_]{0,59}")


def _code(value: Any) -> bool:
    """An AppError code such as `queue_unavailable`, never an error message."""
    return isinstance(value, str) and _CODE.fullmatch(value) is not None


# core/ imports no feature code, so these repeat values defined elsewhere.
# tests/test_analytics.py fails when the two drift apart.
_JOURNEY = _one_of("job_seeker", "founder", "explore", "meet_people", "general")
_METHOD = _one_of("password", "google")
_STAGE = _one_of(
    "researched",
    "contacted",
    "responded",
    "interviewing",
    "closed",
    "rejected",
    "found",
    "replied",
)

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
    Event.search_started: {"journey": _JOURNEY},
    Event.search_finished: {
        "journey": _JOURNEY,
        "result": _one_of("completed", "failed", "stopped"),
        "error_code": _code,
        "duration_seconds": _count,
    },
    Event.draft_created: {
        "journey": _JOURNEY,
        "step": _count,
        "channel": _one_of("email", "linkedin"),
    },
    Event.message_scheduled: {"journey": _JOURNEY, "step": _count},
    Event.message_sent: {
        "journey": _JOURNEY,
        "step": _count,
        "type": _one_of("outreach", "reply"),
        "delivery": _one_of("now", "scheduled"),
    },
    Event.reply_received: {"journey": _JOURNEY},
    Event.email_bounced: {"journey": _JOURNEY},
    Event.stage_changed: {
        "type": _one_of("company", "person"),
        "from": _STAGE,
        "to": _STAGE,
    },
    Event.match_rated: {"verdict": _one_of("up", "down")},
    Event.item_saved: {
        "kind": _one_of(
            "industry",
            "problem",
            "company",
            "product",
            "person",
            "opening",
            "primer",
            "community",
            "finding",
        )
    },
    Event.meeting_saved: {"journey": _JOURNEY},
    Event.resume_tailoring_started: {},
    Event.product_created: {},
    Event.deal_result_saved: {"result": _one_of("won", "not_yet", "no")},
    Event.introduction_written: {},
    Event.industry_requested: {},
    Event.assistant_message_sent: {"has_files": _flag},
    Event.project_created: {},
    Event.notification_action_taken: {"action": _one_of("opened", "researched", "dismissed")},
    Event.account_connected: {
        "provider": _one_of(
            "apollo",
            "gmail",
            "hunter",
            "openai",
            "groq",
            "modelscope",
            "gemini",
            "xai",
            "claude",
            "prospeo",
        )
    },
}

_client: AsyncPosthog | None = None
_process_source = Source.user
_request_source: ContextVar[Source | None] = ContextVar("analytics_source", default=None)


def startup_analytics(source: Source) -> None:
    """`source` is who acts in this process by default: people in the API,
    the system in the worker. Call it inside the running event loop."""
    global _client, _process_source
    _process_source = source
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
    _request_source.set(Source.agent)


def capture(event: Event, *, user_id: UUID | None, **labels: Any) -> None:
    """Queues one event. Labels that are None are left out.

    `user_id` is None only for `account_deleted`: naming the person there would
    start a new record for someone who asked to be forgotten."""
    client = _client
    if client is None:
        return
    given = {name: value for name, value in labels.items() if value is not None}
    refused = _refused(event, given)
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
                **given,
                "source": (_request_source.get() or _process_source).value,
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
