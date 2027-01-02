"""Staff actions. Each one checks current state first, records reason, case
reference, before and after in the audit trail, and never sends mail."""

from __future__ import annotations

import secrets
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin_panel import db as panel_db
from app.admin_panel import peers
from app.admin_panel.access import audit
from app.admin_panel.runs import operation_out, retry_block
from app.admin_panel.schemas import (
    ActionResult,
    ExportCreated,
    FeedRebuildResponse,
    OperationResponse,
    OutreachPauseRequest,
    RetryRequest,
    SensitiveRequest,
    StaffInvite,
    StaffUpdate,
)
from app.core.admin_audit import AdminAuditAction, AdminAuditOutcome
from app.core.admin_auth import AdminActor
from app.core.errors import AppError
from app.core.security import hash_opaque_token
from app.db.admin import admin_users

_EXPORT_TTL = timedelta(minutes=15)


def _details(body: SensitiveRequest, **extra: Any) -> dict[str, Any]:
    return {"case_reference": body.case_reference, **extra}


async def _user_or_404(db: AsyncSession, user_id: UUID):  # type: ignore[no-untyped-def]
    user = await panel_db.get_user(db, user_id)
    if user is None:
        raise AppError("user_not_found", "Account not found", status_code=404)
    return user


async def force_logout(
    db: AsyncSession, request: Request, actor: AdminActor, user_id: UUID, body: SensitiveRequest
) -> ActionResult:
    await _user_or_404(db, user_id)
    revoked = await panel_db.revoke_refresh_tokens(db, user_id)
    event = await audit(
        db,
        request,
        actor,
        AdminAuditAction.USERS_FORCE_LOGOUT,
        target_user_id=user_id,
        reason=body.reason,
        note=body.note,
        details=_details(body, sessions_revoked=revoked),
    )
    await db.commit()
    return ActionResult(
        ok=True,
        audit_event_id=event,
        detail=f"{revoked} session(s) revoked. An open tab keeps working for up to 15 minutes.",
    )


async def set_disabled(
    db: AsyncSession,
    request: Request,
    actor: AdminActor,
    user_id: UUID,
    body: SensitiveRequest,
    *,
    disabled: bool,
) -> ActionResult:
    user = await _user_or_404(db, user_id)
    before = user.disabled_at is not None
    if before == disabled:
        raise AppError(
            "state_changed",
            "The account is already " + ("disabled" if disabled else "enabled"),
            status_code=409,
        )
    await panel_db.set_disabled(db, user_id, disabled)
    revoked = await panel_db.revoke_refresh_tokens(db, user_id) if disabled else 0
    event = await audit(
        db,
        request,
        actor,
        AdminAuditAction.USERS_DISABLE if disabled else AdminAuditAction.USERS_ENABLE,
        target_user_id=user_id,
        reason=body.reason,
        note=body.note,
        details=_details(
            body,
            before={"disabled": before},
            after={"disabled": disabled},
            sessions_revoked=revoked,
        ),
    )
    await db.commit()
    detail = (
        "Disabled. Sign-in, new runs and sends are blocked."
        if disabled
        else "Enabled. Sends that missed their time are not replayed; the person reschedules them."
    )
    return ActionResult(ok=True, audit_event_id=event, detail=detail)


async def mark_verified(
    db: AsyncSession, request: Request, actor: AdminActor, user_id: UUID, body: SensitiveRequest
) -> ActionResult:
    user = await _user_or_404(db, user_id)
    if user.email_verified_at is not None:
        raise AppError("state_changed", "The email is already verified", status_code=409)
    if not body.note:
        raise AppError(
            "proof_required", "Describe the proof of email ownership in the note", status_code=422
        )
    await panel_db.set_verified(db, user_id)
    event = await audit(
        db,
        request,
        actor,
        AdminAuditAction.USERS_MARK_VERIFIED,
        target_user_id=user_id,
        reason=body.reason,
        note=body.note,
        details=_details(body, before={"verified": False}, after={"verified": True}),
    )
    await db.commit()
    return ActionResult(ok=True, audit_event_id=event, detail="Email marked verified.")


async def create_export(
    db: AsyncSession, request: Request, actor: AdminActor, user_id: UUID, body: SensitiveRequest
) -> ExportCreated:
    await _user_or_404(db, user_id)
    token = secrets.token_urlsafe(32)
    expires = datetime.now(UTC) + _EXPORT_TTL
    await panel_db.add_export(
        db,
        user_id=user_id,
        created_by=actor.user.id,
        token_hash=hash_opaque_token(token),
        expires_at=expires,
    )
    event = await audit(
        db,
        request,
        actor,
        AdminAuditAction.USERS_EXPORT,
        target_user_id=user_id,
        reason=body.reason,
        note=body.note,
        details=_details(body, expires_at=expires.isoformat()),
    )
    await db.commit()
    return ExportCreated(download_token=token, expires_at=expires, audit_event_id=event)


async def redeem_export(
    db: AsyncSession, request: Request, actor: AdminActor, token: str
) -> dict[str, Any]:
    row = await panel_db.claim_export(db, hash_opaque_token(token))
    if row is None:
        await audit(
            db,
            request,
            actor,
            AdminAuditAction.USERS_EXPORT_REDEEM,
            outcome=AdminAuditOutcome.REFUSED,
            details={"why": "used, expired or unknown"},
        )
        await db.commit()
        raise AppError(
            "export_unavailable", "This download was used or has expired", status_code=410
        )
    if row.created_by != actor.user.id:
        await db.rollback()
        await db.refresh(actor.user)  # the rollback expired it
        await audit(
            db,
            request,
            actor,
            AdminAuditAction.USERS_EXPORT_REDEEM,
            outcome=AdminAuditOutcome.REFUSED,
            details={"why": "another staff member's export"},
        )
        await db.commit()
        raise AppError(
            "export_unavailable", "This download belongs to another staff member", status_code=403
        )
    data = await panel_db.export_rows(db, row.user_id)
    await audit(
        db,
        request,
        actor,
        AdminAuditAction.USERS_EXPORT_REDEEM,
        target_user_id=row.user_id,
        details={"export_id": str(row.id)},
    )
    await db.commit()
    return {
        "user_id": str(row.user_id),
        "exported_at": datetime.now(UTC).isoformat(),
        "tables": {
            name: [{k: _plain(v) for k, v in r._mapping.items()} for r in rows]
            for name, rows in data.items()
        },
    }


def _plain(value: Any) -> Any:
    if isinstance(value, (datetime,)):
        return value.isoformat()
    if isinstance(value, UUID):
        return str(value)
    return value


async def retry(
    db: AsyncSession, request: Request, actor: AdminActor, run_id: UUID, body: RetryRequest
) -> OperationResponse:
    existing = await panel_db.find_operation(db, actor.user.id, body.idempotency_key)
    if existing is not None:
        if existing.target_id != str(run_id):
            raise AppError(
                "idempotency_conflict", "This key was used for another run", status_code=409
            )
        return operation_out(existing)
    run = await panel_db.get_run(db, run_id)
    if run is None:
        raise AppError("run_not_found", "Run not found", status_code=404)
    if run.status != body.expected_status:
        raise AppError(
            "state_changed", f"The run is now {run.status}; reload first", status_code=409
        )
    blocked = await retry_block(db, run)
    if blocked:
        raise AppError("retry_not_allowed", blocked, status_code=409)
    user_id, goal_id, kind = run.user_id, run.goal_id, run.kind
    params, subject = run.params, run.subject
    event = await audit(
        db,
        request,
        actor,
        AdminAuditAction.RUNS_RETRY,
        target_user_id=user_id,
        target_type="pipeline_run",
        target_id=str(run_id),
        reason=body.reason,
        note=body.note,
        details=_details(body, kind=kind, original_status=run.status),
    )
    op = await panel_db.add_operation(
        db,
        kind="run_retry",
        status="running",
        admin_user_id=actor.user.id,
        idempotency_key=body.idempotency_key,
        target_type="pipeline_run",
        target_id=str(run_id),
        target_user_id=user_id,
        reason=body.reason.value,
        case_reference=body.case_reference,
        audit_event_id=event,
        started_at=datetime.now(UTC),
    )
    await db.commit()
    from app.goals.runs import start_goal_run

    try:
        new_run = await start_goal_run(
            db,
            user_id=user_id,
            goal_id=goal_id,
            kind=kind,  # type: ignore[arg-type]
            params=params,
            subject=subject,
        )
        op.status, op.result = (
            "succeeded",
            {"new_run_id": str(new_run.id), "new_status": new_run.status},
        )
    except AppError as exc:
        op.status, op.safe_error = "failed", exc.message
    op.finished_at = datetime.now(UTC)
    db.add(op)
    await db.commit()
    return operation_out(op)


async def get_operation(
    db: AsyncSession, operation_id: UUID, actor: AdminActor
) -> OperationResponse:
    row = await panel_db.get_operation(db, operation_id)
    if row is None:
        raise AppError("operation_not_found", "Operation not found", status_code=404)
    return operation_out(row)


async def pause_outreach(
    db: AsyncSession, request: Request, actor: AdminActor, body: OutreachPauseRequest
):  # type: ignore[no-untyped-def]
    if body.user_id is not None:
        await _user_or_404(db, body.user_id)
    row = await panel_db.add_pause(
        db,
        user_id=body.user_id,
        reason=body.reason.value,
        case_reference=body.case_reference,
        created_by=actor.user.id,
        expires_at=datetime.now(UTC) + timedelta(hours=body.hours),
    )
    await audit(
        db,
        request,
        actor,
        AdminAuditAction.OUTREACH_PAUSE,
        target_user_id=body.user_id,
        target_type="outreach_pause",
        target_id=str(row.id),
        reason=body.reason,
        note=body.note,
        details=_details(body, scope="user" if body.user_id else "all", hours=body.hours),
    )
    await db.commit()
    return row


async def lift_pause(
    db: AsyncSession, request: Request, actor: AdminActor, pause_id: UUID, body: SensitiveRequest
):  # type: ignore[no-untyped-def]
    row = await panel_db.lift_pause(db, pause_id, actor.user.id)
    if row is None:
        raise AppError("pause_not_found", "Pause not found", status_code=404)
    await audit(
        db,
        request,
        actor,
        AdminAuditAction.OUTREACH_RESUME,
        target_user_id=row.user_id,
        target_type="outreach_pause",
        target_id=str(row.id),
        reason=body.reason,
        note=body.note,
        details=_details(body),
    )
    await db.commit()
    return row


async def rebuild_feed(
    db: AsyncSession, request: Request, actor: AdminActor, body: SensitiveRequest
) -> FeedRebuildResponse:
    result, state = await peers.call(
        "inroad-intelligence",
        "POST",
        "/admin/v1/feed/rebuild",
        actor_id=str(actor.user.id),
        reason=body.reason.value,
        scope=peers.ADMIN_WRITE_SCOPE,
    )
    result_state = result.get("state") if isinstance(result, dict) else None
    accepted = state.state == "ok" and result_state in ("queued", "already_running")
    outcome = AdminAuditOutcome.SUCCEEDED if accepted else AdminAuditOutcome.FAILED
    await audit(
        db,
        request,
        actor,
        AdminAuditAction.INTEL_REBUILD_FEED,
        target_type="intel_feed",
        target_id="opportunity_feed",
        reason=body.reason,
        note=body.note,
        outcome=outcome,
        details=_details(body, peer=state.state, result=result_state),
    )
    await db.commit()
    if not accepted:
        raise AppError(
            "feed_rebuild_unavailable",
            "The opportunity service could not accept the rebuild. Try again when it is available.",
            status_code=503,
        )
    return FeedRebuildResponse(state=result_state, operation_id=None)


# ---------- staff ----------


async def invite(
    db: AsyncSession, request: Request, actor: AdminActor, body: StaffInvite
) -> ActionResult:
    email = body.email.strip().lower()
    if await admin_users.get_by_email(db, email=email) is not None:
        raise AppError("admin_exists", "That staff member already exists", status_code=409)
    row = await admin_users.create(
        db, email=email, name=body.name, role=body.role, created_by=actor.user.id
    )
    event = await audit(
        db,
        request,
        actor,
        AdminAuditAction.ADMINS_INVITE,
        target_type="admin_user",
        target_id=str(row.id),
        reason=body.reason,
        note=body.note,
        details=_details(body, role=body.role),
    )
    await db.commit()
    return ActionResult(ok=True, audit_event_id=event, detail="Invited. They sign in with Google.")


async def update_staff(
    db: AsyncSession, request: Request, actor: AdminActor, admin_id: UUID, body: StaffUpdate
) -> ActionResult:
    await admin_users.lock_all(db)
    row = await admin_users.get_by_id(db, admin_user_id=admin_id)
    if row is None:
        raise AppError("admin_not_found", "Staff member not found", status_code=404)
    before = {"role": row.role, "status": row.status}
    new_role = body.role or row.role
    new_status = body.status or row.status
    leaves_owner = (
        row.role == "owner"
        and row.status == "active"
        and (new_role != "owner" or new_status != "active")
    )
    if leaves_owner and await admin_users.active_owner_count(db) <= 1:
        raise AppError("last_owner", "The last active owner cannot be changed", status_code=409)
    row.role, row.status = new_role, new_status
    if new_status != "active" or new_role != before["role"]:
        # Permissions are recomputed per request; ending sessions makes the
        # change take effect on the next page, not at token expiry.
        await admin_users.revoke_sessions(db, admin_user_id=row.id)
    event = await audit(
        db,
        request,
        actor,
        AdminAuditAction.ADMINS_UPDATE,
        target_type="admin_user",
        target_id=str(row.id),
        reason=body.reason,
        note=body.note,
        details=_details(body, before=before, after={"role": new_role, "status": new_status}),
    )
    await db.commit()
    return ActionResult(ok=True, audit_event_id=event, detail="Saved. Their sessions were ended.")


async def revoke_staff_sessions(
    db: AsyncSession, request: Request, actor: AdminActor, admin_id: UUID, body: SensitiveRequest
) -> ActionResult:
    row = await admin_users.get_by_id(db, admin_user_id=admin_id)
    if row is None:
        raise AppError("admin_not_found", "Staff member not found", status_code=404)
    await admin_users.revoke_sessions(db, admin_user_id=row.id)
    event = await audit(
        db,
        request,
        actor,
        AdminAuditAction.ADMINS_REVOKE,
        target_type="admin_user",
        target_id=str(row.id),
        reason=body.reason,
        note=body.note,
        details=_details(body),
    )
    await db.commit()
    return ActionResult(ok=True, audit_event_id=event, detail="All their sessions were ended.")
