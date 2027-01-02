from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.admin_panel import guards as admin_guards
from app.core.errors import AppError
from app.core.settings import settings
from app.db import send_guard as guard_db
from app.models.do_not_contact import DoNotContact
from app.schemas.send_guard import DoNotContactIn

DAILY_WINDOW = timedelta(hours=24)

_BLOCKED = AppError(
    "recipient_do_not_contact",
    "You asked not to contact this address, so it was not sent.",
    status_code=409,
)
_BAD_ENTRY = AppError(
    "invalid_do_not_contact",
    "Enter a full email address or a domain like example.com.",
    status_code=422,
)
_ENTRY_NOT_FOUND = AppError("do_not_contact_not_found", "Entry not found", status_code=404)


def _split(email: str) -> tuple[str, str]:
    address = email.strip().lower()
    return address, address.rpartition("@")[2]


_TRUSTED = frozenset({"published", "verified"})
_RISKY = frozenset({"accept_all", "unverified", "unknown"})
_URL = re.compile(r"(?:https?://|www\.)[^\s<>()]+", re.IGNORECASE)


def count_links(body: str) -> int:
    return len(_URL.findall(body or ""))


def check_message(
    *, email_status: str | None, body: str, sequence_index: int, allow_risky: bool
) -> None:
    """The refusals that depend only on the message: who it goes to and what
    it says. Raised before anything is recorded."""
    if settings.send_trust_gate_enabled:
        status = email_status or "unknown"
        if status == "bounced":
            raise AppError(
                "email_bounced",
                "Mail to this address bounced before, so it was not sent.",
                status_code=409,
            )
        if status not in _TRUSTED and (status not in _RISKY or not allow_risky):
            raise AppError(
                "email_not_trusted",
                "This address is not checked. Send anyway only if you are sure it is right.",
                status_code=409,
                details={"email_status": status, "can_send_anyway": status in _RISKY},
            )
    if count_links(body) > 1:
        raise AppError(
            "too_many_links",
            "Keep it to one link. Emails with several links land in spam more often.",
            status_code=422,
        )
    if sequence_index > settings.followups_max:
        raise AppError(
            "followup_limit",
            f"At most {settings.followups_max} follow-ups. Let this one rest.",
            status_code=422,
        )


def daily_cap(first_send: datetime | None, now: datetime) -> int:
    """A new sender starts slow: the cap grows with days since their first send."""
    days = 0 if first_send is None else (now - first_send).days
    (short, long), (short_cap, long_cap) = settings.send_ramp_days, settings.send_ramp_caps
    if days < short:
        cap = short_cap
    elif days < long:
        cap = long_cap
    else:
        cap = settings.send_daily_cap
    return min(cap, settings.send_daily_cap)


async def _check_blocked(db: AsyncSession, *, user_id: UUID, address: str, domain: str) -> None:
    if await guard_db.is_blocked(db, user_id=user_id, email=address, domain=domain):
        raise _BLOCKED


async def check_not_blocked(db: AsyncSession, *, user_id: UUID, email: str) -> None:
    """For a path that puts a message in front of an address without sending
    it, such as a Gmail draft."""
    address, domain = _split(email)
    if await guard_db.is_blocked(db, user_id=user_id, email=address, domain=domain):
        raise AppError(
            "recipient_do_not_contact",
            "You asked not to contact this address, so no draft was made.",
            status_code=409,
        )


async def _check_history(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, address: str, now: datetime
) -> None:
    """The refusals that come from earlier sends: the contact window and a run
    of bounces."""
    if settings.contact_window_days > 0:
        last = await guard_db.last_send_from_other_goal(
            db,
            user_id=user_id,
            goal_id=goal_id,
            email=address,
            since=now - timedelta(days=settings.contact_window_days),
        )
        if last is not None:
            available = last + timedelta(days=settings.contact_window_days)
            raise AppError(
                "contact_window_active",
                "You already emailed this person from another goal. Wait until "
                f"{available.date().isoformat()} before writing again.",
                status_code=409,
                details={"available_on": available.date().isoformat()},
            )

    bounced = await guard_db.recent_bounces(
        db,
        user_id=user_id,
        window=settings.send_bounce_window,
        since=now - timedelta(days=settings.send_bounce_days),
    )
    if bounced >= settings.send_bounce_limit:
        raise AppError(
            "send_paused_bounces",
            f"{bounced} of your recent emails bounced. Check the addresses before sending more.",
            status_code=409,
        )


async def check_recipient(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, email: str, now: datetime
) -> None:
    """What would refuse a send to this address at `now`, whatever the message
    says. Asked when a send is scheduled, so it fails then and not silently
    later."""
    address, domain = _split(email)
    await _check_blocked(db, user_id=user_id, address=address, domain=domain)
    await _check_history(db, user_id=user_id, goal_id=goal_id, address=address, now=now)


async def check_and_record(
    db: AsyncSession,
    *,
    user_id: UUID,
    goal_id: UUID,
    email: str,
    email_status: str | None = None,
    body: str = "",
    sequence_index: int = 0,
    allow_risky: bool = False,
    now: datetime | None = None,
) -> UUID:
    """Every journey's send path calls this before anything leaves. Refuses an
    account on hold (disabled, or paused by staff), then a blocked address,
    then an untrusted address, too many links or too
    many follow-ups, then an address already emailed from another goal
    inside the contact window, a run of bounces, a send too soon after the
    last, then a full day. On success the send is on the ledger,
    uncommitted, so it commits or rolls back with the send itself. Returns
    the ledger id for `release`."""
    address, domain = _split(email)
    await guard_db.lock_user_sends(db, user_id=user_id)
    if await admin_guards.sending_held(db, user_id):
        raise admin_guards.SENDING_HELD
    await _check_blocked(db, user_id=user_id, address=address, domain=domain)
    check_message(
        email_status=email_status, body=body, sequence_index=sequence_index, allow_risky=allow_risky
    )

    now = now or datetime.now(UTC)
    await _check_history(db, user_id=user_id, goal_id=goal_id, address=address, now=now)

    first_send, last_send = await guard_db.first_and_last_send(db, user_id=user_id)
    gap = settings.send_min_gap_seconds
    if last_send is not None and (now - last_send).total_seconds() < gap:
        wait = max(1, int(gap - (now - last_send).total_seconds()))
        raise AppError(
            "send_too_soon",
            f"Wait {wait} seconds before the next email. Sending in bursts looks like spam.",
            status_code=429,
            details={"retry_after_seconds": wait},
            headers={"Retry-After": str(wait)},
        )

    cap = daily_cap(first_send, now)
    sent_today = await guard_db.count_sends_since(db, user_id=user_id, since=now - DAILY_WINDOW)
    if sent_today >= cap:
        raise AppError(
            "send_cap_reached",
            f"You have sent {cap} emails in the last 24 hours. Try again later.",
            status_code=429,
            details={"cap": cap},
        )
    return await guard_db.record_send(db, user_id=user_id, goal_id=goal_id, email=address)


async def release(db: AsyncSession, *, user_id: UUID, ledger_id: UUID) -> None:
    await guard_db.release_send(db, user_id=user_id, ledger_id=ledger_id)


def _normalise(body: DoNotContactIn) -> tuple[str, str]:
    value = body.value.strip().lower().removeprefix("@")
    if " " in value:
        raise _BAD_ENTRY
    if body.kind == "email":
        local, _, domain = value.partition("@")
        if not local or "." not in domain:
            raise _BAD_ENTRY
    elif "@" in value or "." not in value:
        raise _BAD_ENTRY
    return body.kind, value


async def list_blocked(db: AsyncSession, *, user_id: UUID) -> list[DoNotContact]:
    return await guard_db.list_blocked(db, user_id=user_id)


async def add_blocked(db: AsyncSession, *, user_id: UUID, body: DoNotContactIn) -> DoNotContact:
    kind, value = _normalise(body)
    return await guard_db.add_blocked(
        db, user_id=user_id, kind=kind, value=value, reason=body.reason
    )


async def remove_blocked(db: AsyncSession, *, user_id: UUID, entry_id: UUID) -> None:
    if not await guard_db.remove_blocked(db, user_id=user_id, entry_id=entry_id):
        raise _ENTRY_NOT_FOUND


async def remove_blocked_value(db: AsyncSession, *, user_id: UUID, body: DoNotContactIn) -> None:
    """As remove_blocked, for a caller that names the entry instead of its id."""
    kind, value = _normalise(body)
    entries = await list_blocked(db, user_id=user_id)
    entry = next((e for e in entries if (e.kind, e.value) == (kind, value)), None)
    if entry is None:
        raise _ENTRY_NOT_FOUND
    await remove_blocked(db, user_id=user_id, entry_id=entry.id)
