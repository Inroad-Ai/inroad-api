from __future__ import annotations

import base64
from datetime import UTC, datetime, timedelta
from io import BytesIO
from uuid import uuid4

import httpx
import pdfplumber
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

from app.core.admin_audit import AdminAuditAction, AdminReason
from app.core.admin_auth import AdminActor
from app.core.admin_permissions import AdminPermission, has_permission
from app.core.admin_security import create_admin_session_token
from app.core.errors import AppError
from app.core.settings import settings
from app.db.admin import jobs as jobs_db
from app.db.session import get_db
from app.main import create_app
from app.models.admin_audit_event import AdminAuditEvent
from app.models.admin_job import AdminJob
from app.models.admin_session import AdminSession
from app.models.admin_user import AdminUser
from app.models.connection import Connection
from app.models.user import User
from app.services.admin import jobs as jobs_service
from app.services.admin.service_client import AdminPeerClient, AdminPeerError
from app.services.admin.user_export_pdf import render_user_data_export_pdf


def _actor(admin: AdminUser) -> AdminActor:
    return AdminActor(
        user=admin,
        session_id=uuid4(),
        session_expires_at=datetime.now(UTC) + timedelta(hours=1),
    )


async def _route_token(db_session, *, role: str) -> tuple[str, User]:
    admin = AdminUser(email=f"route-{role}-{uuid4()}@example.test", name=role.title(), role=role)
    user = User(email=f"route-user-{uuid4()}@example.test")
    db_session.add_all((admin, user))
    await db_session.flush()
    session_id = uuid4()
    token, expires_at = create_admin_session_token(admin_user_id=admin.id, session_id=session_id)
    db_session.add(
        AdminSession(
            id=session_id,
            admin_user_id=admin.id,
            expires_at=expires_at,
            user_agent="pytest",
        )
    )
    await db_session.flush()
    return token, user


async def _noop(*_args: object, **_kwargs: object) -> None:
    return None


class _RateLimitRedis:
    async def incr(self, _key: str) -> int:
        return 1

    async def expire(self, _key: str, _seconds: int) -> bool:
        return True


@pytest.mark.asyncio
@pytest.mark.parametrize("role,expected", (("viewer", 403), ("support", 403), ("operator", 202)))
async def test_export_route_enforces_phase_five_roles(
    db_session, monkeypatch, role: str, expected: int
):
    monkeypatch.setattr(settings, "admin_enabled", True)
    monkeypatch.setattr("app.core.admin_auth.get_arq_pool", lambda: _RateLimitRedis())
    monkeypatch.setattr(jobs_service, "_enqueue", _noop)
    monkeypatch.setattr(jobs_service, "notify", _noop)
    token, user = await _route_token(db_session, role=role)
    app = create_app()

    async def test_db():
        yield db_session

    app.dependency_overrides[get_db] = test_db
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            response = await client.post(
                f"/admin/users/{user.id}/export",
                headers={"Authorization": f"Bearer {token}"},
                json={"reason": "data_request"},
            )
        assert response.status_code == expected
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "role,expected", (("viewer", 403), ("support", 403), ("operator", 403), ("owner", 202))
)
async def test_delete_route_is_owner_only(db_session, monkeypatch, role: str, expected: int):
    monkeypatch.setattr(settings, "admin_enabled", True)
    monkeypatch.setattr("app.core.admin_auth.get_arq_pool", lambda: _RateLimitRedis())
    monkeypatch.setattr(jobs_service, "_enqueue", _noop)
    monkeypatch.setattr(jobs_service, "notify", _noop)
    token, user = await _route_token(db_session, role=role)
    app = create_app()

    async def test_db():
        yield db_session

    app.dependency_overrides[get_db] = test_db
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            response = await client.post(
                f"/admin/users/{user.id}/delete",
                headers={"Authorization": f"Bearer {token}"},
                json={"reason": "data_request", "confirm": user.email},
            )
        assert response.status_code == expected
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_export_is_safe_audited_and_downloads_once(db_session, monkeypatch):
    admin = AdminUser(email="operator@example.test", name="Operator", role="operator")
    user = User(
        email="person@example.test",
        hashed_password="never-export-this-password-hash",
        google_sub="never-export-this-google-sub",
    )
    db_session.add_all((admin, user))
    await db_session.flush()
    db_session.add(
        Connection(
            user_id=user.id,
            provider="apollo",
            encrypted_api_key="never-export-this-key",
            status="connected",
        )
    )
    await db_session.flush()

    async def queued(_: object) -> None:
        return None

    monkeypatch.setattr(jobs_service, "_enqueue", queued)
    monkeypatch.setattr(jobs_service, "notify", queued)
    job = await jobs_service.create_export(
        db_session,
        actor=_actor(admin),
        user_id=user.id,
        reason=AdminReason.DATA_REQUEST,
        note="requested by account holder",
        request_id="request-export",
    )
    peer = _Peer(db_session, user.id)
    await jobs_service.process_admin_job_in_session(db_session, job.id, peer_client=peer)  # type: ignore[arg-type]
    await db_session.refresh(job)

    assert job.status == "succeeded"
    assert job.payload is not None
    assert job.payload["content_type"] == "application/pdf"
    pdf = base64.b64decode(job.payload["content_base64"])
    assert pdf.startswith(b"%PDF")
    with pdfplumber.open(BytesIO(pdf)) as document:
        exported_text = "\n".join(page.extract_text() or "" for page in document.pages)
    serialized = exported_text
    for forbidden in (
        "never-export-this-password-hash",
        "never-export-this-google-sub",
        "never-export-this-key",
        "hashed_password",
        "google_sub",
        "encrypted_api_key",
    ):
        assert forbidden not in serialized
    assert user.email in exported_text

    event = await db_session.scalar(
        select(AdminAuditEvent).where(AdminAuditEvent.action == AdminAuditAction.USERS_EXPORT)
    )
    assert event is not None
    assert event.details["job_id"] == str(job.id)
    assert user.email not in str(event.details)
    assert "never-export" not in str(event.details)

    token = jobs_service.download_token(job)
    first = await jobs_db.consume_export(db_session, job_id=job.id, token=token)
    assert first is not None
    await db_session.commit()
    assert await jobs_db.consume_export(db_session, job_id=job.id, token=token) is None


def test_pdf_export_renders_every_section_and_nested_value() -> None:
    payload = {
        "user": {"email": "customer@example.test", "email_verified": True},
        "profile": {"first_name": "Amina", "target_roles": ["Platform Engineer"]},
        "settings": {"timezone": "Asia/Karachi"},
        "companies": [{"domain": "example.test", "stage": "researching"}],
        "people": [{"name": "Jordan Lee", "title": "VP Engineering"}],
        "outreach": [{"subject": "Introduction", "channel": "email"}],
        "connections": [{"provider": "gmail", "status": "connected"}],
        "notifications": [{"title": "Hiring signal", "seen_at": None}],
        "llm_assignments": [{"purpose": "resume_parse", "model": "model-a"}],
        "llm_usage": [{"provider": "gemini", "model": "gemini-test", "total_tokens": 321}],
        "research_runs": [{"domain": "example.test", "partial": False}],
        "pipeline_runs": [{"kind": "company_match", "status": "succeeded"}],
        "pipeline_steps": [{"step_name": "discover_candidates", "status": "succeeded"}],
        "audit_history": [{"action": "users.view", "outcome": "success"}],
        "intelligence_feed": {
            "status": "available",
            "items": [{"headline": "Platform hiring signal"}],
        },
    }

    pdf = render_user_data_export_pdf(payload, user_id="user-reference")
    with pdfplumber.open(BytesIO(pdf)) as document:
        text = "\n".join(page.extract_text() or "" for page in document.pages)

    for expected in (
        "customer@example.test",
        "Amina",
        "Platform Engineer",
        "Asia/Karachi",
        "example.test",
        "Jordan Lee",
        "VP Engineering",
        "Introduction",
        "gmail",
        "Hiring signal",
        "resume_parse",
        "model-a",
        "gemini-test",
        "321",
        "company_match",
        "discover_candidates",
        "users.view",
        "Platform hiring signal",
    ):
        assert expected in text


@pytest.mark.asyncio
async def test_expired_export_link_fails(db_session):
    admin = AdminUser(email="operator-expired@example.test", name="Operator", role="operator")
    user = User(email="expired@example.test")
    db_session.add_all((admin, user))
    await db_session.flush()
    job = AdminJob(
        kind="export",
        status="succeeded",
        user_id=user.id,
        requested_by=admin.id,
        reason=AdminReason.DATA_REQUEST.value,
        expires_at=datetime.now(UTC) - timedelta(seconds=1),
    )
    db_session.add(job)
    await db_session.flush()
    token = jobs_service.download_token(job)
    job.download_token_hash = jobs_db.hash_download_token(token)
    await db_session.flush()
    assert await jobs_db.consume_export(db_session, job_id=job.id, token=token) is None


@pytest.mark.asyncio
async def test_stale_running_job_is_reclaimed_with_bounded_attempts(db_session):
    admin = AdminUser(email="recovery-owner@example.test", name="Owner", role="owner")
    user = User(email="recovery-user@example.test")
    db_session.add_all((admin, user))
    await db_session.flush()
    now = datetime.now(UTC)
    job = AdminJob(
        kind="delete",
        status="running",
        user_id=user.id,
        requested_by=admin.id,
        reason=AdminReason.OPERATIONS.value,
        attempt_count=1,
        started_at=now - timedelta(minutes=11),
    )
    db_session.add(job)
    await db_session.flush()

    reclaimed, exhausted = await jobs_db.reclaim_stale(db_session, now=now)
    assert reclaimed == [job]
    assert exhausted == []
    assert job.status == "pending"
    assert job.next_attempt_at == now
    claimed = await jobs_db.claim(db_session, job.id, now=now)
    assert claimed is job and job.attempt_count == 2

    job.started_at = now - timedelta(minutes=11)
    job.attempt_count = 3
    reclaimed, exhausted = await jobs_db.reclaim_stale(db_session, now=now)
    assert reclaimed == []
    assert exhausted == [job]
    assert job.status == "failed"
    assert job.error_code == "job_timeout"


@pytest.mark.asyncio
async def test_export_download_is_private_and_not_cacheable(db_session, monkeypatch):
    monkeypatch.setattr(settings, "admin_enabled", True)
    token, user = await _route_token(db_session, role="operator")
    admin_query = select(AdminUser).where(AdminUser.email.like("route-operator%"))
    admin = await db_session.scalar(admin_query)
    assert admin is not None
    job = AdminJob(
        kind="export",
        status="succeeded",
        user_id=user.id,
        requested_by=admin.id,
        reason=AdminReason.DATA_REQUEST.value,
        payload={
            "content_type": "application/pdf",
            "filename": f"inroad-user-{user.id}.pdf",
            "content_base64": base64.b64encode(b"%PDF-1.4 test artifact").decode("ascii"),
        },
        expires_at=datetime.now(UTC) + timedelta(hours=1),
    )
    db_session.add(job)
    await db_session.flush()
    download = jobs_service.download_token(job)
    job.download_token_hash = jobs_db.hash_download_token(download)
    await db_session.flush()
    app = create_app()

    async def test_db():
        yield db_session

    app.dependency_overrides[get_db] = test_db
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            speculative_get = await client.get(
                f"/admin/exports/{job.id}?token={download}",
                headers={"Authorization": f"Bearer {token}"},
            )
            response = await client.post(
                f"/admin/exports/{job.id}/download?token={download}",
                headers={"Authorization": f"Bearer {token}"},
            )
            repeated = await client.post(
                f"/admin/exports/{job.id}/download?token={download}",
                headers={"Authorization": f"Bearer {token}"},
            )
        assert speculative_get.status_code == 200
        assert speculative_get.headers["content-type"].startswith("application/json")
        assert speculative_get.json()["download_url"].endswith(f"/download?token={download}")
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store, private"
        assert response.headers["pragma"] == "no-cache"
        assert response.headers["content-type"] == "application/pdf"
        assert response.headers["content-disposition"].endswith(f'inroad-user-{user.id}.pdf"')
        assert response.content.startswith(b"%PDF")
        assert repeated.status_code == 410
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_admin_peer_client_sends_signed_attributed_delete_request():
    calls: list[tuple[str, str]] = []

    async def signer(*, audience: str, scope: str) -> str:
        calls.append((audience, scope))
        return "signed-admin-write-token"

    actor_id = str(uuid4())

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "DELETE"
        assert str(request.url) == "https://intelligence.test/internal/admin/users/abc"
        assert request.headers["authorization"] == "Bearer signed-admin-write-token"
        assert request.headers["inroad-admin-actor"] == actor_id
        assert request.headers["inroad-admin-reason"] == "operations"
        return httpx.Response(204, request=request)

    client = AdminPeerClient(
        base_url="https://intelligence.test",
        audience="inroad-intelligence",
        signer=signer,
        transport=httpx.MockTransport(handler),
    )
    assert (
        await client.request(
            "DELETE",
            "/internal/admin/users/abc",
            scope="admin:write",
            actor_id=actor_id,
            reason="operations",
        )
        is None
    )
    assert calls == [("inroad-intelligence", "admin:write")]


@pytest.mark.asyncio
@pytest.mark.parametrize("status", (403, 422, 503))
async def test_admin_peer_client_preserves_peer_failure_status(status: int):
    async def signer(**_: str) -> str:
        return "signed-token"

    client = AdminPeerClient(
        base_url="https://intelligence.test",
        audience="inroad-intelligence",
        signer=signer,
        transport=httpx.MockTransport(lambda request: httpx.Response(status, request=request)),
    )
    with pytest.raises(AdminPeerError) as error:
        await client.request("DELETE", "/internal/admin/users/abc", scope="admin:write")
    assert error.value.status_code == status


class _Peer:
    def __init__(self, db, user_id, *, fail: bool = False):
        self.db = db
        self.user_id = user_id
        self.fail = fail
        self.calls: list[tuple[str, str, str]] = []

    async def request(self, method: str, path: str, *, scope: str, **_: object) -> None:
        assert await self.db.scalar(select(func.count()).where(User.id == self.user_id)) == 1
        self.calls.append((method, path, scope))
        if self.fail:
            raise AdminPeerError(503, "intelligence_unavailable")


@pytest.mark.asyncio
async def test_delete_calls_intelligence_before_api_and_failure_preserves_user(db_session):
    admin = AdminUser(email="owner-delete@example.test", name="Owner", role="owner")
    success_user = User(email="delete-success@example.test")
    failed_user = User(email="delete-failed@example.test")
    db_session.add_all((admin, success_user, failed_user))
    await db_session.flush()
    success_user_id = success_user.id
    failed_user_id = failed_user.id

    success = AdminJob(
        kind="delete",
        user_id=success_user_id,
        requested_by=admin.id,
        reason=AdminReason.DATA_REQUEST.value,
    )
    failed = AdminJob(
        kind="delete",
        user_id=failed_user_id,
        requested_by=admin.id,
        reason=AdminReason.DATA_REQUEST.value,
    )
    db_session.add_all((success, failed))
    await db_session.flush()

    success_peer = _Peer(db_session, success_user_id)
    await jobs_service.process_admin_job_in_session(
        db_session,
        success.id,
        peer_client=success_peer,  # type: ignore[arg-type]
    )
    assert success_peer.calls == [
        ("DELETE", f"/internal/admin/users/{success_user_id}", "admin:write")
    ]
    assert await db_session.get(User, success_user_id) is None

    failed_peer = _Peer(db_session, failed_user_id, fail=True)
    await jobs_service.process_admin_job_in_session(
        db_session,
        failed.id,
        peer_client=failed_peer,  # type: ignore[arg-type]
    )
    assert await db_session.get(User, failed_user_id) is not None
    await db_session.refresh(failed)
    assert failed.status == "failed"
    event = await db_session.scalar(
        select(AdminAuditEvent).where(
            AdminAuditEvent.target_user_id == failed_user_id,
            AdminAuditEvent.outcome == "failed",
        )
    )
    assert event is not None
    assert "delete-failed@example.test" not in str(event.details)


def test_export_and_delete_permissions_match_proposal() -> None:
    assert not has_permission("viewer", AdminPermission.USERS_EXPORT)
    assert not has_permission("support", AdminPermission.USERS_EXPORT)
    assert has_permission("operator", AdminPermission.USERS_EXPORT)
    assert has_permission("owner", AdminPermission.USERS_EXPORT)
    assert all(
        not has_permission(role, AdminPermission.USERS_DELETE)
        for role in ("viewer", "support", "operator")
    )
    assert has_permission("owner", AdminPermission.USERS_DELETE)


def test_removed_user_actions_are_not_published(monkeypatch) -> None:
    monkeypatch.setattr(settings, "admin_enabled", True)
    schema = create_app().openapi()
    assert "/admin/users/{user_id}/mark-verified" not in schema["paths"]
    assert "/admin/users/{user_id}/rebuild-feed" not in schema["paths"]
    permission_values = set(schema["components"]["schemas"]["AdminPermission"]["enum"])
    assert "users.mark_verified" not in permission_values
    assert "intel.rebuild_feed" not in permission_values


@pytest.mark.asyncio
async def test_delete_rejects_wrong_confirmation(db_session):
    admin = AdminUser(email="owner-confirm@example.test", name="Owner", role="owner")
    user = User(email="confirm-me@example.test")
    db_session.add_all((admin, user))
    await db_session.flush()
    with pytest.raises(AppError, match="Type the user's email") as error:
        await jobs_service.create_delete(
            db_session,
            actor=_actor(admin),
            user_id=user.id,
            reason=AdminReason.DATA_REQUEST,
            note=None,
            confirm="wrong@example.test",
            request_id=None,
        )
    assert error.value.status_code == 422
