"""Audited signal-source actions that inroad-sourcing carries out."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.admin_audit import AdminAuditAction, AdminAuditOutcome
from app.core.admin_auth import AdminActor
from app.core.errors import AppError
from app.core.settings import settings
from app.db.admin import audit_events
from app.schemas.admin.sourcing import AdminSourceActionIn
from app.services.admin.service_client import AdminPeerClient, AdminPeerError


async def run_source_action(
    db: AsyncSession,
    *,
    actor: AdminActor,
    source_id: UUID,
    action: AdminAuditAction,
    operation: str,
    body: AdminSourceActionIn,
    request_id: str | None,
    peer_client: AdminPeerClient | None = None,
) -> dict[str, Any]:
    # Audited before the call: an action sourcing accepted can never be left
    # without a record because our own write failed afterwards.
    await audit_events.record(
        db,
        action=action,
        admin_user_id=actor.user.id,
        target_type="source",
        target_id=str(source_id),
        reason=body.reason,
        note=body.note,
        request_id=request_id,
        details={"operation": action.value},
    )
    await db.commit()
    try:
        client = peer_client or AdminPeerClient(
            base_url=settings.sourcing_base_url, audience="inroad-sourcing"
        )
        return await client.request(
            "POST",
            f"/internal/admin/sources/{source_id}/{operation}",
            scope="admin:write",
            json_body={"confirm": body.confirm} if body.confirm is not None else None,
            actor_id=str(actor.user.id),
            reason=body.reason.value,
        )
    except AdminPeerError as exc:
        await audit_events.record(
            db,
            action=action,
            outcome=AdminAuditOutcome.FAILED,
            admin_user_id=actor.user.id,
            target_type="source",
            target_id=str(source_id),
            reason=body.reason,
            note=body.note,
            request_id=request_id,
            details={"error_code": exc.code},
        )
        await db.commit()
        raise AppError(
            exc.code, "The sourcing service is unavailable.", status_code=exc.status_code
        ) from None
