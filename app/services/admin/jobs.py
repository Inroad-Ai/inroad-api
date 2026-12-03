from __future__ import annotations

import base64
import hashlib
import hmac
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.admin_audit import AdminAuditAction, AdminAuditOutcome, AdminReason
from app.core.admin_auth import AdminActor
from app.core.arq_pool import get_arq_pool
from app.core.errors import AppError
from app.core.settings import settings
from app.db.admin import audit_events
from app.db.admin import jobs as jobs_db
from app.db.admin import users as users_db
from app.db.session import async_session_factory
from app.models.admin_job import AdminJob
from app.services.admin.service_client import AdminPeerClient, AdminPeerError
from app.services.admin.slack_notify import notify
from app.services.admin.user_export_pdf import render_user_data_export_pdf
from app.services.user_data_export import build_user_data_export


def download_token(job: AdminJob) -> str:
    if job.expires_at is None:
        raise ValueError("export is not ready")
    message = f"{job.id}:{int(job.expires_at.timestamp())}".encode()
    digest = hmac.new(settings.admin_jwt_secret.encode(), message, hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


async def _enqueue(job_id: UUID) -> None:
    pool = get_arq_pool()
    await pool.enqueue_job(
        "process_admin_job", str(job_id), _queue_name=settings.admin_arq_queue_name
    )


async def recover_stale_admin_jobs(_: dict | None = None) -> None:
    """Requeue bounded abandoned lifecycle jobs after a worker crash.

    The external Intelligence deletion is idempotent. Replaying it before
    deleting the API user therefore restores the required ordering without a
    distributed transaction.
    """
    async with async_session_factory() as db:
        reclaimed, exhausted = await jobs_db.reclaim_stale(db)
        for job in exhausted:
            await audit_events.record(
                db,
                action=(
                    AdminAuditAction.USERS_DELETE
                    if job.kind == "delete"
                    else AdminAuditAction.USERS_EXPORT
                ),
                admin_user_id=job.requested_by,
                target_user_id=job.user_id,
                target_type="user",
                target_id=str(job.user_id),
                reason=AdminReason(job.reason),
                outcome=AdminAuditOutcome.FAILED,
                details={"job_id": str(job.id), "error_code": "job_timeout"},
            )
        await db.commit()
    for job in reclaimed:
        try:
            await _enqueue(job.id)
        except Exception:
            # The retained pending job will be retried by the next recovery
            # pass; never discard a recoverable lifecycle operation.
            continue


async def create_export(
    db: AsyncSession,
    *,
    actor: AdminActor,
    user_id: UUID,
    reason: AdminReason,
    note: str | None,
    request_id: str | None,
) -> AdminJob:
    user = await users_db.get_user(db, user_id=user_id)
    if user is None:
        raise AppError("admin_user_not_found", "User was not found.", status_code=404)
    job = await jobs_db.create(
        db,
        kind="export",
        user_id=user_id,
        requested_by=actor.user.id,
        reason=reason.value,
        note=note,
    )
    await audit_events.record(
        db,
        action=AdminAuditAction.USERS_EXPORT,
        admin_user_id=actor.user.id,
        target_user_id=user_id,
        target_type="user",
        target_id=str(user_id),
        reason=reason,
        note=note,
        request_id=request_id,
        details={"job_id": str(job.id)},
    )
    await db.commit()
    try:
        await _enqueue(job.id)
    except Exception:
        job.status = "failed"
        job.error_code = "queue_unavailable"
        job.completed_at = datetime.now(UTC)
        await audit_events.record(
            db,
            action=AdminAuditAction.USERS_EXPORT,
            admin_user_id=actor.user.id,
            target_user_id=user_id,
            target_type="user",
            target_id=str(user_id),
            reason=reason,
            outcome=AdminAuditOutcome.FAILED,
            details={"job_id": str(job.id), "error_code": job.error_code},
        )
        await db.commit()
        raise AppError(
            "admin_queue_unavailable", "The export could not be queued.", status_code=503
        ) from None
    await notify("Inroad admin action queued: users.export.")
    return job


async def create_delete(
    db: AsyncSession,
    *,
    actor: AdminActor,
    user_id: UUID,
    reason: AdminReason,
    note: str | None,
    confirm: str | None,
    request_id: str | None,
) -> AdminJob:
    user = await users_db.get_user(db, user_id=user_id)
    if user is None:
        raise AppError("admin_user_not_found", "User was not found.", status_code=404)
    if confirm != user.email:
        raise AppError(
            "confirmation_mismatch", "Type the user's email to confirm.", status_code=422
        )
    job = await jobs_db.create(
        db,
        kind="delete",
        user_id=user_id,
        requested_by=actor.user.id,
        reason=reason.value,
        note=note,
    )
    await audit_events.record(
        db,
        action=AdminAuditAction.USERS_DELETE,
        admin_user_id=actor.user.id,
        target_user_id=user_id,
        target_type="user",
        target_id=str(user_id),
        reason=reason,
        note=note,
        request_id=request_id,
        details={"job_id": str(job.id)},
    )
    await db.commit()
    try:
        await _enqueue(job.id)
    except Exception:
        job.status = "failed"
        job.error_code = "queue_unavailable"
        job.completed_at = datetime.now(UTC)
        await audit_events.record(
            db,
            action=AdminAuditAction.USERS_DELETE,
            admin_user_id=actor.user.id,
            target_user_id=user_id,
            target_type="user",
            target_id=str(user_id),
            reason=reason,
            outcome=AdminAuditOutcome.FAILED,
            details={"job_id": str(job.id), "error_code": job.error_code},
        )
        await db.commit()
        raise AppError(
            "admin_queue_unavailable", "The deletion could not be queued.", status_code=503
        ) from None
    await notify("Inroad admin action queued: users.delete.")
    return job


async def _execute_job(
    db: AsyncSession, job: AdminJob, *, peer_client: AdminPeerClient | None = None
) -> None:
    if job.kind == "export":
        user = await users_db.get_user(db, user_id=job.user_id)
        if user is None:
            raise AppError("admin_user_not_found", "User was not found.", status_code=404)
        export = await build_user_data_export(db, user=user)
        try:
            client = peer_client or AdminPeerClient(
                base_url=settings.intelligence_base_url, audience="inroad-intelligence"
            )
            export["intelligence_feed"] = await client.request(
                "GET",
                f"/internal/admin/users/{job.user_id}/feed",
                scope="admin:read",
            )
        except AdminPeerError as exc:
            # The report remains useful when Intelligence is temporarily down,
            # but it must state that the external section could not be read.
            export["intelligence_feed"] = {
                "status": "unavailable",
                "error_code": exc.code,
                "items": [],
            }
        pdf = render_user_data_export_pdf(export, user_id=str(user.id))
        job.payload = {
            "content_type": "application/pdf",
            "filename": f"inroad-user-{user.id}.pdf",
            "content_base64": base64.b64encode(pdf).decode("ascii"),
        }
        job.expires_at = datetime.now(UTC) + timedelta(hours=1)
        job.download_token_hash = jobs_db.hash_download_token(download_token(job))
        return
    if job.kind == "delete":
        client = peer_client or AdminPeerClient(
            base_url=settings.intelligence_base_url, audience="inroad-intelligence"
        )
        await client.request(
            "DELETE",
            f"/internal/admin/users/{job.user_id}",
            scope="admin:write",
            actor_id=str(job.requested_by),
            reason=job.reason,
        )
        await users_db.delete_user(db, user_id=job.user_id)
        return
    raise RuntimeError("unknown_admin_job")


async def process_admin_job_in_session(
    db: AsyncSession, job_id: UUID, *, peer_client: AdminPeerClient | None = None
) -> None:
    job = await jobs_db.claim(db, job_id)
    if job is None:
        return
    # Persist the claim before an external call. If the worker crashes after
    # Intelligence accepts an idempotent delete but before the local delete
    # commits, recovery can see this durable ``running`` job and retry it.
    await db.commit()
    try:
        await _execute_job(db, job, peer_client=peer_client)
        job.status = "succeeded"
        job.completed_at = datetime.now(UTC)
        await db.commit()
    except Exception as exc:
        await db.rollback()
        failed = await jobs_db.get(db, job_id)
        if failed is None:
            return
        failed.status = "failed"
        failed.error_code = getattr(exc, "code", None) or (
            exc.code if isinstance(exc, AdminPeerError) else type(exc).__name__.lower()[:64]
        )
        failed.completed_at = datetime.now(UTC)
        await audit_events.record(
            db,
            action=(
                AdminAuditAction.USERS_DELETE
                if failed.kind == "delete"
                else AdminAuditAction.USERS_EXPORT
            ),
            admin_user_id=failed.requested_by,
            target_user_id=failed.user_id,
            target_type="user",
            target_id=str(failed.user_id),
            reason=AdminReason(failed.reason),
            outcome=AdminAuditOutcome.FAILED,
            details={"job_id": str(failed.id), "error_code": failed.error_code},
        )
        await db.commit()


async def process_admin_job(_: dict, job_id: str) -> None:
    async with async_session_factory() as db:
        await process_admin_job_in_session(db, UUID(job_id))
