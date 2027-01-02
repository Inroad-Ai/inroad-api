"""Shared test builders. Kept out of conftest.py so they can be imported by
name rather than threaded through as fixtures."""

from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import hash_password
from app.db import users as users_db
from app.models.billing import CreditLot

TEST_PASSWORD = "correcthorsebattery"


async def make_user(db_session: AsyncSession, email: str) -> uuid.UUID:
    """Creates the account already verified. Tests that care about the
    verification flow itself drive signup() instead."""
    user = await users_db.create_user(
        db_session,
        email=email,
        hashed_password=hash_password(TEST_PASSWORD),
        email_verified=True,
    )
    return user.id


def token_from_email(body: str) -> str:
    match = re.search(r"[?&]token=([^\s&]+)", body)
    assert match, f"no token link in email body: {body!r}"
    return match.group(1)


async def give_credits(db, user_id, credits: int = 350) -> None:
    """A pack, as if it had just been bought."""
    db.add(
        CreditLot(
            user_id=user_id,
            source="pack",
            order_id=f"pack-{user_id}",
            granted=credits,
            remaining=credits,
            expires_at=datetime.now(UTC) + timedelta(days=30),
        )
    )
    await db.flush()
