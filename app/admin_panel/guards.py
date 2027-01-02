"""Checks the product paths make so a staff decision takes effect: a disabled
account starts no new run and sends nothing, and a staff pause holds sends."""

from __future__ import annotations

from uuid import UUID

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin_panel import db as panel_db
from app.core.auth import require_user_id
from app.core.errors import AppError
from app.db.session import get_db

SENDING_HELD = AppError(
    "sending_on_hold",
    "Sending from this account is on hold right now, so nothing was sent.",
    status_code=409,
)
RUNS_HELD = AppError("account_disabled", "This account is disabled.", status_code=403)


async def sending_held(db: AsyncSession, user_id: UUID) -> bool:
    """True when this account's sends must wait. Held drafts keep their time;
    one that waits past the overdue window is never sent late."""
    if await panel_db.users_disabled(db, user_id):
        return True
    return await panel_db.active_pause(db, user_id) is not None


async def runs_held(db: AsyncSession, user_id: UUID) -> bool:
    return await panel_db.users_disabled(db, user_id)


async def require_runs_allowed(db: AsyncSession, user_id: UUID) -> None:
    """Called where a run is about to be created: an access token issued before
    the account was disabled stays valid for a few minutes."""
    if await runs_held(db, user_id):
        raise RUNS_HELD


async def require_research_allowed(
    user_id: UUID = Depends(require_user_id), db: AsyncSession = Depends(get_db)
) -> None:
    """For the routes that start company research, which makes no run row."""
    await require_runs_allowed(db, user_id)
