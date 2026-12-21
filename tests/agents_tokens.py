"""Real Ed25519 service tokens for tests, signed the way inroad-api signs
them for this service. Lives under tests/; nothing in app/ imports it."""

from __future__ import annotations

import base64
import json
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat


def b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


class Issuer:
    __test__ = False

    def __init__(self, name: str = "inroad-api", kid: str = "k-1") -> None:
        self.name = name
        self.kid = kid
        self.key = Ed25519PrivateKey.generate()

    @property
    def public_b64(self) -> str:
        return b64(self.key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw))

    def entry(self) -> dict[str, Any]:
        return {"issuer": self.name, "subjects": [self.name], "keys": {self.kid: self.public_b64}}

    def token(self, scope: str, *, audience: str = "inroad-api") -> str:
        now = datetime.now(UTC)
        payload = {
            "iss": self.name,
            "sub": self.name,
            "aud": audience,
            "scope": scope,
            "iat": int(now.timestamp()),
            "nbf": int(now.timestamp()),
            "exp": int((now + timedelta(minutes=2)).timestamp()),
            "jti": "test-jti",
        }
        return jwt.encode(
            payload, self.key, algorithm="EdDSA", headers={"kid": self.kid, "typ": "JWT"}
        )


def trusted(*entries: dict[str, Any]) -> str:
    return json.dumps(list(entries))


AGENTS = Issuer("inroad-agents", "k-agents")
ALL_SCOPES = "tools:read tools:write"


def bearer(scope: str = ALL_SCOPES, issuer: Issuer = AGENTS) -> dict[str, str]:
    return {"Authorization": f"Bearer {issuer.token(scope)}"}
