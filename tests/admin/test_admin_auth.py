from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from fastapi import Request
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core import admin_security
from app.core.admin_audit import AdminAuditAction
from app.core.admin_auth import require_admin
from app.core.errors import AppError
from app.core.settings import settings
from app.models.admin_audit_event import AdminAuditEvent
from app.models.admin_login_code import AdminLoginCode
from app.models.admin_user import AdminUser
from app.services.admin import auth as admin_auth

_BROWSER = "k" * 43
_DIGEST = admin_security.browser_digest(_BROWSER)


def _request() -> Request:
    return Request({"type": "http", "method": "GET", "path": "/admin/me", "headers": []})


@pytest.mark.asyncio
async def test_revoked_and_disabled_admin_sessions_are_refused(db_session, monkeypatch):
    monkeypatch.setattr(settings, "admin_jwt_secret", "a" * 48)
    owner = await admin_auth.admin_users.create_owner(
        db_session, email="owner@example.com", name="Owner Example"
    )
    code = await admin_auth.issue_login_code(db_session, email=owner.email, digest=_DIGEST)
    token, _, _ = await admin_auth.exchange_login_code(
        db_session, code=code, browser_key=_BROWSER, user_agent="pytest"
    )
    actor = await require_admin(_request(), authorization=f"Bearer {token}", db=db_session)
    assert actor.user.id == owner.id

    await admin_auth.logout(db_session, admin_user_id=owner.id, session_id=actor.session_id)
    with pytest.raises(AppError, match="invalid or expired"):
        await require_admin(_request(), authorization=f"Bearer {token}", db=db_session)

    code = await admin_auth.issue_login_code(db_session, email=owner.email, digest=_DIGEST)
    active_token, _, _ = await admin_auth.exchange_login_code(
        db_session, code=code, browser_key=_BROWSER, user_agent="pytest"
    )
    owner.status = "disabled"
    await db_session.flush()
    with pytest.raises(AppError, match="invalid or expired"):
        await require_admin(_request(), authorization=f"Bearer {active_token}", db=db_session)


def test_admin_jwt_requires_expected_audience_and_type(monkeypatch):
    monkeypatch.setattr(settings, "admin_jwt_secret", "a" * 48)
    import jwt

    for audience, token_type in (("wrong", "admin_session"), ("inroad-admin", "access")):
        token = jwt.encode(
            {
                "sub": str(uuid4()),
                "sid": str(uuid4()),
                "aud": audience,
                "type": token_type,
                "exp": 4_102_444_800,
            },
            settings.admin_jwt_secret,
            algorithm="HS256",
        )
        with pytest.raises(jwt.PyJWTError):
            admin_security.decode_admin_session_token(token)


@pytest.mark.parametrize("missing_claim", ("sub", "sid", "aud", "type", "iat", "exp"))
def test_admin_jwt_requires_every_session_claim(monkeypatch, missing_claim: str):
    monkeypatch.setattr(settings, "admin_jwt_secret", "a" * 48)
    import jwt

    claims = {
        "sub": str(uuid4()),
        "sid": str(uuid4()),
        "aud": admin_security.ADMIN_AUDIENCE,
        "type": admin_security.ADMIN_SESSION_TYPE,
        "iat": datetime.now(UTC),
        "exp": datetime.now(UTC) + timedelta(minutes=5),
    }
    del claims[missing_claim]
    token = jwt.encode(claims, settings.admin_jwt_secret, algorithm="HS256")

    with pytest.raises(jwt.PyJWTError):
        admin_security.decode_admin_session_token(token)


def test_expired_admin_jwt_is_refused(monkeypatch):
    monkeypatch.setattr(settings, "admin_jwt_secret", "a" * 48)
    import jwt

    expired = jwt.encode(
        {
            "sub": str(uuid4()),
            "sid": str(uuid4()),
            "aud": "inroad-admin",
            "type": "admin_session",
            "iat": datetime.now(UTC) - timedelta(minutes=1),
            "exp": datetime.now(UTC) - timedelta(seconds=1),
        },
        settings.admin_jwt_secret,
        algorithm="HS256",
    )
    with pytest.raises(jwt.ExpiredSignatureError):
        admin_security.decode_admin_session_token(expired)


def test_admin_login_code_uses_exactly_32_random_bytes(monkeypatch):
    requested_sizes: list[int] = []

    def fake_token_bytes(size: int) -> bytes:
        requested_sizes.append(size)
        return b"a" * size

    monkeypatch.setattr(admin_security.secrets, "token_bytes", fake_token_bytes)
    assert admin_security.create_admin_login_code()
    assert requested_sizes == [32]


def test_login_metadata_requires_short_lived_admin_server_signature(monkeypatch):
    monkeypatch.setattr(settings, "admin_jwt_secret", "a" * 48)
    import jwt

    token = jwt.encode(
        {
            "aud": admin_security.ADMIN_LOGIN_METADATA_AUDIENCE,
            "type": admin_security.ADMIN_LOGIN_METADATA_TYPE,
            "user_agent": "browser-test",
            "exp": datetime.now(UTC) + timedelta(seconds=30),
        },
        settings.admin_jwt_secret,
        algorithm="HS256",
    )
    assert admin_security.decode_login_metadata(token) == "browser-test"

    wrong_type = jwt.encode(
        {
            "aud": admin_security.ADMIN_LOGIN_METADATA_AUDIENCE,
            "type": "admin_session",
            "user_agent": "browser-test",
            "exp": datetime.now(UTC) + timedelta(seconds=30),
        },
        settings.admin_jwt_secret,
        algorithm="HS256",
    )
    with pytest.raises(jwt.PyJWTError):
        admin_security.decode_login_metadata(wrong_type)


@pytest.mark.asyncio
async def test_expired_login_code_is_refused_and_auth_events_store_request_ids(
    db_session, monkeypatch
):
    monkeypatch.setattr(settings, "admin_jwt_secret", "a" * 48)
    owner = await admin_auth.admin_users.create_owner(
        db_session, email="owner@example.com", name="Owner Example"
    )
    code = await admin_auth.issue_login_code(
        db_session, email=owner.email, digest=_DIGEST, request_id="request-login-code"
    )
    await db_session.execute(
        update(AdminLoginCode)
        .where(AdminLoginCode.code_hash == admin_security.login_code_hash(code, _DIGEST))
        .values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
    )

    with pytest.raises(AppError, match="invalid or expired"):
        await admin_auth.exchange_login_code(
            db_session,
            code=code,
            browser_key=_BROWSER,
            user_agent="browser-test",
            request_id="request-exchange",
        )

    event = await db_session.scalar(
        select(AdminAuditEvent).where(
            AdminAuditEvent.action == AdminAuditAction.LOGIN_CODE_ISSUED.value
        )
    )
    assert event is not None
    assert event.request_id == "request-login-code"


@pytest.mark.asyncio
async def test_unknown_google_email_refusal_is_persisted_with_request_id(db_session):
    with pytest.raises(AppError, match="not an approved"):
        await admin_auth.issue_login_code(
            db_session,
            email="unknown@example.com",
            digest=_DIGEST,
            request_id="request-refused-login",
        )

    event = await db_session.scalar(
        select(AdminAuditEvent).where(
            AdminAuditEvent.action == AdminAuditAction.LOGIN_REFUSED.value
        )
    )
    assert event is not None
    assert event.admin_user_id is None
    assert event.outcome == "refused"
    assert event.request_id == "request-refused-login"


@pytest.mark.asyncio
async def test_login_code_can_be_consumed_by_only_one_concurrent_transaction(test_database_url):
    """Prove the UPDATE … RETURNING predicate prevents a double exchange."""
    engine = create_async_engine(test_database_url)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    owner_id = uuid4()
    code_hash = admin_security.login_code_hash("concurrent-code", _DIGEST)
    try:
        async with sessions.begin() as session:
            session.add(
                AdminUser(
                    id=owner_id,
                    email=f"concurrency-{owner_id}@example.test",
                    name="Concurrency Test",
                    role="owner",
                    status="active",
                )
            )
        async with sessions.begin() as session:
            session.add(
                AdminLoginCode(
                    admin_user_id=owner_id,
                    code_hash=code_hash,
                    expires_at=datetime.now(UTC) + timedelta(minutes=1),
                )
            )

        start = asyncio.Event()

        async def consume_once() -> bool:
            await start.wait()
            async with sessions.begin() as session:
                consumed = await admin_auth.login_codes.consume(session, code_hash=code_hash)
                return consumed is not None

        first = asyncio.create_task(consume_once())
        second = asyncio.create_task(consume_once())
        start.set()
        assert sorted(await asyncio.gather(first, second)) == [False, True]
    finally:
        async with sessions.begin() as session:
            await session.execute(
                delete(AdminLoginCode).where(AdminLoginCode.code_hash == code_hash)
            )
            await session.execute(delete(AdminUser).where(AdminUser.id == owner_id))
        await engine.dispose()


@pytest.mark.asyncio
async def test_a_login_code_works_once_and_only_for_the_browser_that_started(
    db_session, monkeypatch
):
    monkeypatch.setattr(settings, "admin_jwt_secret", "a" * 48)
    owner = await admin_auth.admin_users.create_owner(
        db_session, email="owner@example.com", name="Owner Example"
    )
    await db_session.commit()
    code = await admin_auth.issue_login_code(db_session, email=owner.email, digest=_DIGEST)

    async def exchange(browser_key: str):
        return await admin_auth.exchange_login_code(
            db_session, code=code, browser_key=browser_key, user_agent="pytest"
        )

    with pytest.raises(AppError, match="invalid or expired"):
        await exchange("z" * 43)
    await db_session.refresh(owner)
    # The refusal did not spend the code: the right browser still gets in, once.
    _, _, admin = await exchange(_BROWSER)
    assert admin.id == owner.id
    with pytest.raises(AppError, match="invalid or expired"):
        await exchange(_BROWSER)
