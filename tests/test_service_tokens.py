"""A-03 token issuance: what the signer puts in a token, how long it caches
one, how it refuses bad configuration, and the client sending it. The
golden token below is also verified by inroad-sourcing's
tests/test_service_auth_keys.py; both sides must change together."""

from __future__ import annotations

import base64
import contextlib
import io
import json
import uuid
from datetime import UTC, datetime, timedelta
from unittest import mock

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from pydantic import SecretStr

from app.core import service_tokens as st
from app.core.settings import settings
from app.services import sourcing_client as sc

pytestmark = pytest.mark.asyncio

SEED = bytes(range(32))
KEY = Ed25519PrivateKey.from_private_bytes(SEED)
PUBLIC = KEY.public_key()
NOW = datetime(2026, 10, 22, 12, 0, tzinfo=UTC)
GOLDEN_PUBLIC_KEY = "A6EHv_POEL4dcN0Y50vAmWfk1jCbpQ1fHdyGZBJVMbg"
GOLDEN_TOKEN = (
    "eyJhbGciOiJFZERTQSIsImtpZCI6ImdvbGRlbi0yMDI2LTEwIiwidHlwIjoiSldUIn0."
    "eyJpc3MiOiJpbnJvYWQtYXBpIiwic3ViIjoiaW5yb2FkLWFwaSIsImF1ZCI6Imlucm9hZC1zb3VyY2luZyIsInNjb3Bl"
    "IjoicmVzZWFyY2g6Y29sbGVjdCIsImlhdCI6MTc5MjY3MDQwMCwibmJmIjoxNzkyNjcwNDAwLCJleHAiOjE3OTI2NzA1"
    "MjAsImp0aSI6IjAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAxIn0."
    "WG0valNf9nkKvx_FrG-dy3DGbE8-p0Z4na7kp2jeEpkpPFB7my-wnAaW2_mn4A7JZk3YoSckWS79B87P5GPlAA"
)


def b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


SEED_B64 = b64(SEED)


def signer(clock=lambda: NOW, lifetime=timedelta(minutes=2), key_id="golden-2026-10"):
    return st.ServiceTokenSigner(
        issuer="inroad-api", key_id=key_id, private_key=KEY, lifetime=lifetime, clock=clock
    )


def decode(token: str) -> dict:
    return jwt.decode(
        token,
        PUBLIC,
        algorithms=["EdDSA"],
        audience="inroad-sourcing",
        options={"verify_exp": False, "verify_iat": False, "verify_nbf": False},
    )


async def test_the_signer_reproduces_the_cross_repo_golden_token():
    with mock.patch.object(st.uuid, "uuid4", return_value=uuid.UUID(int=1)):
        token = await signer()(audience="inroad-sourcing", scope="research:collect")

    assert token == GOLDEN_TOKEN
    assert b64(PUBLIC.public_bytes(Encoding.Raw, PublicFormat.Raw)) == GOLDEN_PUBLIC_KEY


async def test_a_token_carries_exactly_the_contract_claims():
    token = await signer()(audience="inroad-sourcing", scope="research:read")

    header = jwt.get_unverified_header(token)
    claims = decode(token)
    assert header == {"alg": "EdDSA", "kid": "golden-2026-10", "typ": "JWT"}
    assert set(claims) == {"iss", "sub", "aud", "scope", "iat", "nbf", "exp", "jti"}
    assert claims["iss"] == claims["sub"] == "inroad-api"
    assert claims["aud"] == "inroad-sourcing"
    assert claims["scope"] == "research:read"
    assert claims["iat"] == claims["nbf"] == int(NOW.timestamp())
    assert claims["exp"] - claims["iat"] == 120


async def test_a_token_is_cached_per_scope_and_reissued_before_expiry():
    now = [NOW]
    issue = signer(clock=lambda: now[0])

    first = await issue(audience="inroad-sourcing", scope="research:read")
    assert await issue(audience="inroad-sourcing", scope="research:read") == first
    other = await issue(audience="inroad-sourcing", scope="research:collect")
    assert other != first

    now[0] = NOW + timedelta(seconds=91)  # inside the 30 s refresh margin
    renewed = await issue(audience="inroad-sourcing", scope="research:read")
    assert renewed != first
    assert decode(renewed)["jti"] != decode(first)["jti"]
    assert decode(renewed)["iat"] == int(now[0].timestamp())


@pytest.mark.parametrize("lifetime", [timedelta(seconds=30), timedelta(minutes=16)])
async def test_lifetimes_outside_one_to_fifteen_minutes_are_refused(lifetime):
    with pytest.raises(st.ServiceTokensNotConfigured):
        signer(lifetime=lifetime)


async def test_bad_names_are_refused():
    with pytest.raises(st.ServiceTokensNotConfigured):
        st.ServiceTokenSigner(issuer="Introlee API", key_id="k1", private_key=KEY)
    with pytest.raises(st.ServiceTokensNotConfigured):
        signer(key_id="")
    issue = signer()
    with pytest.raises(ValueError):
        await issue(audience="inroad-sourcing", scope="research collect")
    with pytest.raises(ValueError):
        await issue(audience="https://evil", scope="research:read")


@pytest.fixture
def configured(monkeypatch):
    def configure(*, key_id="k-2026", private=SEED_B64, jwt_secret="user-secret"):
        monkeypatch.setattr(settings, "service_token_key_id", key_id)
        monkeypatch.setattr(settings, "service_token_private_key", SecretStr(private))
        monkeypatch.setattr(settings, "jwt_secret", jwt_secret)
        monkeypatch.setattr(settings, "service_token_issuer", "inroad-api")
        monkeypatch.setattr(settings, "service_token_lifetime_seconds", 120)

    return configure


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"key_id": ""}, "KEY_ID is not set"),
        ({"private": ""}, "PRIVATE_KEY is not set"),
        ({"private": "not base64!!"}, "not base64url"),
        ({"private": b64(b"short")}, "not 32 bytes"),
        ({"private": "same-as-jwt", "jwt_secret": "same-as-jwt"}, "user JWT secret"),
    ],
)
async def test_from_settings_fails_closed_on_missing_or_bad_keys(configured, kwargs, message):
    configured(**kwargs)
    with pytest.raises(st.ServiceTokensNotConfigured, match=message) as raised:
        st.ServiceTokenSigner.from_settings()
    assert SEED_B64 not in str(raised.value)


async def test_from_settings_signs_with_the_configured_key(configured):
    configured()
    token = await st.ServiceTokenSigner.from_settings()(
        audience="inroad-sourcing", scope="research:read"
    )
    assert jwt.get_unverified_header(token)["kid"] == "k-2026"
    assert decode(token)["sub"] == "inroad-api"


async def test_from_admin_settings_uses_the_separate_admin_identity(monkeypatch):
    monkeypatch.setattr(settings, "admin_service_token_key_id", "admin-test-key")
    monkeypatch.setattr(settings, "admin_service_token_private_key", SecretStr(SEED_B64))
    token = await st.ServiceTokenSigner.from_admin_settings()(
        audience="inroad-sourcing", scope="admin:read"
    )
    assert jwt.get_unverified_header(token)["kid"] == "admin-test-key"
    claims = decode(token)
    assert claims["iss"] == claims["sub"] == "inroad-admin"
    assert claims["scope"] == "admin:read"


@pytest.mark.parametrize("missing", ["key_id", "private_key"])
async def test_from_admin_settings_refuses_incomplete_configuration(monkeypatch, missing):
    monkeypatch.setattr(
        settings, "admin_service_token_key_id", "" if missing == "key_id" else "admin-test-key"
    )
    monkeypatch.setattr(
        settings,
        "admin_service_token_private_key",
        SecretStr("" if missing == "private_key" else SEED_B64),
    )
    with pytest.raises(st.ServiceTokensNotConfigured):
        st.ServiceTokenSigner.from_admin_settings()


async def test_the_signer_never_shows_its_key(configured):
    configured()
    issue = st.ServiceTokenSigner.from_settings()
    assert SEED_B64 not in repr(issue)
    assert SEED_B64 not in repr(settings)
    assert SEED_B64 not in str(settings.model_dump())


async def test_generated_keypairs_sign_and_verify():
    key_id, private, public = st.generate_keypair()
    issue = st.ServiceTokenSigner(
        issuer="inroad-api", key_id=key_id, private_key=st.load_private_key(private)
    )
    token = await issue(audience="inroad-sourcing", scope="research:read")
    public_key = Ed25519PublicKey.from_public_bytes(base64.urlsafe_b64decode(public + "=" * 3))
    assert (
        jwt.decode(token, public_key, algorithms=["EdDSA"], audience="inroad-sourcing")["iss"]
        == "inroad-api"
    )


async def test_the_keypair_script_puts_only_the_public_key_in_sourcings_config():
    from scripts import generate_service_keypair

    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        generate_service_keypair.main()
    lines = out.getvalue().splitlines()
    private = next(line for line in lines if line.startswith("INROAD_SERVICE_TOKEN_PRIVATE_KEY="))
    trusted = next(line for line in lines if line.startswith("SERVICE_AUTH_TRUSTED_ISSUERS="))
    private_value = private.split("=", 1)[1]
    assert private_value not in trusted
    entries = json.loads(trusted.split("=", 1)[1].strip("'"))
    assert entries[0]["issuer"] == "inroad-api" and entries[0]["subjects"] == ["inroad-api"]


async def test_the_client_built_from_settings_sends_signed_tokens(configured, monkeypatch):
    configured()
    monkeypatch.setattr(settings, "sourcing_base_url", "http://sourcing.internal")
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            202,
            json={
                "id": str(uuid.uuid4()),
                "request_id": "req-1",
                "domain": "stripe.com",
                "status": "pending",
                "created_at": "2026-10-22T12:00:00Z",
            },
        )

    client = sc.SourcingClient.from_settings()
    client._http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    await client.submit_research("stripe.com", "req-1")

    token = seen[0].headers["authorization"].removeprefix("Bearer ")
    claims = decode(token)
    assert claims["scope"] == sc.SCOPE_RESEARCH_COLLECT == "research:collect"
    assert claims["aud"] == sc.SOURCING_AUDIENCE


async def test_the_client_cannot_be_built_without_a_service_key(configured, monkeypatch):
    configured(key_id="")
    monkeypatch.setattr(settings, "sourcing_base_url", "http://sourcing.internal")
    with pytest.raises(sc.SourcingNotConfigured):
        sc.SourcingClient.from_settings()
