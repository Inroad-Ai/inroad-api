"""Deleting an account, for good. inroad-agents is erased first: if that fails
nothing else is touched and the person can try again. Every table here that
holds their data cascades from the users row. inroad-intelligence's copy is
removed by the next sync, which is why opportunity_snapshots and rating_syncs
outlive the account. Shared public research in inroad-sourcing is not theirs
and stays."""

from __future__ import annotations

import logging
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.billing import service as billing
from app.core.errors import AppError
from app.core.security import verify_password
from app.core.settings import settings
from app.db import users as users_db
from app.services import agents_client
from app.services import auth as auth_service

logger = logging.getLogger(__name__)

_WRONG_EMAIL = AppError(
    "account_email_mismatch",
    "That is not the email of this account. Nothing was deleted.",
    status_code=400,
)
_WRONG_PASSWORD = AppError(
    "invalid_current_password",
    "Your password is not correct. Nothing was deleted.",
    status_code=400,
)
_NOT_NOW = AppError(
    "account_deletion_unavailable",
    "We could not delete everything just now, so nothing was deleted. Try again in a few minutes.",
    status_code=503,
)


async def delete_account(
    db: AsyncSession, *, user_id: UUID, email: str, password: str | None
) -> None:
    user = await auth_service.get_user(db, user_id=user_id)
    if email.strip().lower() != user.email.lower():
        raise _WRONG_EMAIL
    if user.hashed_password is not None and not (
        password and verify_password(password, user.hashed_password)
    ):
        raise _WRONG_PASSWORD

    try:
        # Before anything is deleted: nobody may keep paying for an account that is gone.
        await billing.end_subscription(db, user_id=user_id)
    except AppError as exc:
        raise _NOT_NOW from exc

    if settings.agents_enabled:
        try:
            await agents_client.delete_user(user_id)
        except AppError as exc:
            raise _NOT_NOW from exc

    await users_db.delete_user(db, user_id=user_id)
    logger.info("account deleted", extra={"extra_fields": {"user_id": str(user_id)}})
