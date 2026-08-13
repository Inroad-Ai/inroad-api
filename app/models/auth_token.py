"""Single-use, expiring tokens for email verification and password reset.

One table with a purpose column rather than two identically-shaped ones:
both are "hash it, check it once, burn it", and splitting them would
duplicate every query for no behavioural difference. Only the SHA-256 hash
is stored, the same way refresh tokens are.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Optional

from sqlalchemy import DateTime, ForeignKey, String, func
from sqlalchemy.dialects.postgresql import ENUM, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base

AUTH_TOKEN_PURPOSES = ("email_verification", "password_reset")

# Reused by the migration so the type name can't drift between the two.
auth_token_purpose = ENUM(*AUTH_TOKEN_PURPOSES, name="auth_token_purpose", create_type=False)


class AuthToken(Base):
    __tablename__ = "auth_tokens"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    purpose: Mapped[str] = mapped_column(auth_token_purpose, nullable=False)
    token_hash: Mapped[str] = mapped_column(String, unique=True, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    used_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
