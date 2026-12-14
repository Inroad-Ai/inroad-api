from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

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


async def check_and_record(db: AsyncSession, *, user_id: UUID, goal_id: UUID, email: str) -> UUID:
    """Every journey's send path calls this before anything leaves. Refuses a
    blocked address first, then an address already emailed from another goal
    inside the contact window, then a full day. On success the send is on the
    ledger, uncommitted, so it commits or rolls back with the send itself.
    Returns the ledger id for `release`."""
    address, domain = _split(email)
    await guard_db.lock_user_sends(db, user_id=user_id)
    if await guard_db.is_blocked(db, user_id=user_id, email=address, domain=domain):
        raise _BLOCKED

    now = datetime.now(UTC)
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

    sent_today = await guard_db.count_sends_since(db, user_id=user_id, since=now - DAILY_WINDOW)
    if sent_today >= settings.send_daily_cap:
        raise AppError(
            "send_cap_reached",
            f"You have sent {settings.send_daily_cap} emails in the last 24 hours. "
            "Try again later.",
            status_code=429,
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
