"""A-03 service tokens: short-lived Ed25519-signed JWTs this service presents
to other Inroad services (inroad-sourcing first). The verifying side holds
only the public key. Independent of user authentication: a different key,
a different algorithm, and never JWT_SECRET."""

from __future__ import annotations

import base64
import binascii
import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Protocol

import jwt
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
)

from app.core.settings import settings

ALGORITHM = "EdDSA"
MAX_LIFETIME = timedelta(minutes=15)
_NAME = re.compile(r"^[a-z][a-z0-9-]{0,62}$")
_KID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_SCOPE = re.compile(r"^[a-z][a-z0-9-]*:[a-z][a-z0-9-]*$")
# Reissue this long before expiry, so a token never arrives already stale.
_REFRESH_MARGIN = timedelta(seconds=30)


class ServiceTokenProvider(Protocol):
    """What a service client needs: a bearer token for one audience and
    scope. ServiceTokenSigner in production, a stub in tests."""

    async def __call__(self, *, audience: str, scope: str) -> str: ...


class ServiceTokensNotConfigured(RuntimeError):
    """Carries which setting is wrong, never a key."""


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def generate_keypair() -> tuple[str, str, str]:
    """(key id, private key, public key), both keys base64url raw bytes."""
    private = Ed25519PrivateKey.generate()
    private_raw = private.private_bytes(Encoding.Raw, PrivateFormat.Raw, NoEncryption())
    public_raw = private.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    key_id = f"{datetime.now(UTC):%Y%m%d}-{uuid.uuid4().hex[:8]}"
    return key_id, _b64(private_raw), _b64(public_raw)


def load_private_key(encoded: str) -> Ed25519PrivateKey:
    try:
        raw = base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4))
    except (binascii.Error, ValueError):
        raise ServiceTokensNotConfigured(
            "INROAD_SERVICE_TOKEN_PRIVATE_KEY is not base64url"
        ) from None
    if len(raw) != 32:
        raise ServiceTokensNotConfigured("INROAD_SERVICE_TOKEN_PRIVATE_KEY is not 32 bytes")
    return Ed25519PrivateKey.from_private_bytes(raw)


@dataclass
class _Cached:
    token: str
    expires_at: datetime


class ServiceTokenSigner:
    """A ServiceTokenProvider. Tokens are cached per (audience, scope) and
    reissued shortly before expiry; each carries a fresh jti for the
    callee's audit log."""

    def __init__(
        self,
        *,
        issuer: str,
        key_id: str,
        private_key: Ed25519PrivateKey,
        lifetime: timedelta = timedelta(minutes=2),
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        if not _NAME.match(issuer):
            raise ServiceTokensNotConfigured("INROAD_SERVICE_TOKEN_ISSUER is not a service name")
        if not _KID.match(key_id):
            raise ServiceTokensNotConfigured("INROAD_SERVICE_TOKEN_KEY_ID is not a usable key id")
        if not 2 * _REFRESH_MARGIN <= lifetime <= MAX_LIFETIME:
            raise ServiceTokensNotConfigured("service token lifetime must be 1 to 15 minutes")
        self._issuer = issuer
        self._key_id = key_id
        self._private_key = private_key
        self._lifetime = lifetime
        self._clock = clock
        self._cache: dict[tuple[str, str], _Cached] = {}

    def __repr__(self) -> str:
        return f"ServiceTokenSigner(issuer={self._issuer!r}, key_id={self._key_id!r})"

    @classmethod
    def from_settings(cls) -> ServiceTokenSigner:
        if not settings.service_token_key_id:
            raise ServiceTokensNotConfigured("INROAD_SERVICE_TOKEN_KEY_ID is not set")
        encoded = settings.service_token_private_key.get_secret_value()
        if not encoded:
            raise ServiceTokensNotConfigured("INROAD_SERVICE_TOKEN_PRIVATE_KEY is not set")
        if settings.jwt_secret and encoded == settings.jwt_secret:
            raise ServiceTokensNotConfigured(
                "INROAD_SERVICE_TOKEN_PRIVATE_KEY must not be the user JWT secret"
            )
        return cls(
            issuer=settings.service_token_issuer,
            key_id=settings.service_token_key_id,
            private_key=load_private_key(encoded),
            lifetime=timedelta(seconds=settings.service_token_lifetime_seconds),
        )

    @classmethod
    def from_admin_settings(cls) -> ServiceTokenSigner:
        """Signer used only by the private admin deployment.

        Admin-to-service calls need a distinct key so compromising the public
        API identity cannot grant the privileged ``admin:*`` scopes.
        """
        if not settings.admin_service_token_key_id:
            raise ServiceTokensNotConfigured("INROAD_ADMIN_SERVICE_TOKEN_KEY_ID is not set")
        encoded = settings.admin_service_token_private_key.get_secret_value()
        if not encoded:
            raise ServiceTokensNotConfigured("INROAD_ADMIN_SERVICE_TOKEN_PRIVATE_KEY is not set")
        return cls(
            issuer="inroad-admin",
            key_id=settings.admin_service_token_key_id,
            private_key=load_private_key(encoded),
            lifetime=timedelta(seconds=settings.service_token_lifetime_seconds),
        )

    async def __call__(self, *, audience: str, scope: str) -> str:
        if not _NAME.match(audience) or not _SCOPE.match(scope):
            raise ValueError("audience and scope must be service and scope names")
        now = self._clock()
        cached = self._cache.get((audience, scope))
        if cached is not None and now < cached.expires_at - _REFRESH_MARGIN:
            return cached.token
        issued_at = int(now.timestamp())
        expires_at = issued_at + int(self._lifetime.total_seconds())
        token = jwt.encode(
            {
                "iss": self._issuer,
                "sub": self._issuer,
                "aud": audience,
                "scope": scope,
                "iat": issued_at,
                "nbf": issued_at,
                "exp": expires_at,
                "jti": uuid.uuid4().hex,
            },
            self._private_key,
            algorithm=ALGORITHM,
            headers={"kid": self._key_id, "typ": "JWT"},
        )
        self._cache[(audience, scope)] = _Cached(token, datetime.fromtimestamp(expires_at, UTC))
        return token
