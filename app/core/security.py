"""Password hashing and token issuance for the new native auth stack.

Independent of core/auth.py, which only verifies Supabase-issued JWTs
against Supabase's JWKS. This module signs and verifies our own HS256
tokens against JWT_SECRET.
"""

from __future__ import annotations

import hashlib
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID

import bcrypt
import jwt

from app.core.settings import settings

ACCESS_TOKEN_TTL = timedelta(minutes=15)
REFRESH_TOKEN_TTL = timedelta(days=7)
EMAIL_VERIFICATION_TTL = timedelta(hours=24)
# Short on purpose: a reset link sits in an inbox, which is exactly where a
# stale one is most likely to be found by someone else later.
PASSWORD_RESET_TTL = timedelta(hours=1)

# bcrypt only looks at the first 72 bytes of its input; longer passwords are
# truncated up front so hash and verify agree on what was actually checked.
_BCRYPT_MAX_BYTES = 72


def hash_password(password: str) -> str:
    truncated = password.encode("utf-8")[:_BCRYPT_MAX_BYTES]
    return bcrypt.hashpw(truncated, bcrypt.gensalt()).decode("utf-8")


def verify_password(password: str, hashed_password: str) -> bool:
    truncated = password.encode("utf-8")[:_BCRYPT_MAX_BYTES]
    return bcrypt.checkpw(truncated, hashed_password.encode("utf-8"))


def create_access_token(user_id: UUID) -> str:
    now = datetime.now(timezone.utc)
    payload = {
        "sub": str(user_id),
        "type": "access",
        "iat": now,
        "exp": now + ACCESS_TOKEN_TTL,
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm="HS256")


def decode_access_token(token: str) -> dict[str, Any]:
    """Raises jwt.PyJWTError (expired, bad signature, malformed) on failure;
    callers decide how to turn that into an HTTP response."""
    return jwt.decode(token, settings.jwt_secret, algorithms=["HS256"])


def generate_opaque_token() -> str:
    """Opaque random string, not a JWT. The table backing each of these
    (refresh_tokens, auth_tokens) is already the source of truth for
    validity, which is what makes revoking one possible at all, so a
    signature adds nothing and an opaque token can't be introspected."""
    return secrets.token_urlsafe(48)


def hash_opaque_token(token: str) -> str:
    """SHA-256, not bcrypt: these are already high-entropy random strings,
    not human-chosen passwords, so a slow salted KDF buys nothing here, just
    a stable lookup key that doesn't store the usable token."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()
