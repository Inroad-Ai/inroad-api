"""Who may call each admin panel route, and the shared audit and mask helpers.

Every route names one central permission (checked again on each request, not
by what the navigation shows). Reads of a person's records are audited.
"""

from __future__ import annotations

import base64
import binascii
import json
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.admin_audit import AdminAuditAction, AdminAuditOutcome, AdminReason
from app.core.admin_auth import AdminActor, require_admin_permission
from app.core.admin_permissions import AdminPermission, has_permission
from app.core.errors import AppError
from app.db.admin import audit_events

stats_read = require_admin_permission(AdminPermission.STATS_READ)
health_read = require_admin_permission(AdminPermission.HEALTH_READ)
users_read = require_admin_permission(AdminPermission.USERS_READ)
runs_read = require_admin_permission(AdminPermission.RUNS_READ)
companies_read = require_admin_permission(AdminPermission.COMPANIES_READ)
sourcing_read = require_admin_permission(AdminPermission.SOURCING_READ)
intel_read = require_admin_permission(AdminPermission.INTEL_READ)
ai_usage_read = require_admin_permission(AdminPermission.AI_USAGE_READ)
audit_read_own = require_admin_permission(AdminPermission.AUDIT_READ_OWN)
reveal_pii = require_admin_permission(AdminPermission.USERS_REVEAL_PII)
force_logout = require_admin_permission(AdminPermission.USERS_FORCE_LOGOUT)
disable_user = require_admin_permission(AdminPermission.USERS_DISABLE)
enable_user = require_admin_permission(AdminPermission.USERS_ENABLE)
mark_verified = require_admin_permission(AdminPermission.USERS_MARK_VERIFIED)
export_user = require_admin_permission(AdminPermission.USERS_EXPORT)
retry_runs = require_admin_permission(AdminPermission.RUNS_RETRY)
pause_outreach = require_admin_permission(AdminPermission.OUTREACH_PAUSE)
rebuild_feed = require_admin_permission(AdminPermission.INTEL_REBUILD_FEED)
manage_admins = require_admin_permission(AdminPermission.ADMINS_MANAGE)

MAX_PAGE = 100
WINDOWS = {7, 30, 90}


def can(actor: AdminActor, permission: AdminPermission) -> bool:
    return has_permission(actor.user.role, permission)


def request_id(request: Request) -> str | None:
    return getattr(request.state, "request_id", None)


def window(days: int) -> tuple[datetime, datetime]:
    """One UTC window for every total and detail page: [now - days, now)."""
    if days not in WINDOWS:
        raise AppError("invalid_window", "Window must be 7, 30 or 90 days", status_code=422)
    end = datetime.now(UTC)
    return end - timedelta(days=days), end


def mask_email(email: str | None) -> str | None:
    if not email or "@" not in email:
        return None
    local, _, domain = email.partition("@")
    return f"{local[:1]}{'*' * max(len(local) - 1, 2)}@{domain}"


def mask_name(first: str | None, last: str | None) -> str | None:
    parts = [part for part in (first, last) if part]
    if not parts:
        return None
    return " ".join(f"{part[:1]}." for part in parts)


def encode_cursor(at: datetime, row_id: UUID) -> str:
    raw = json.dumps({"at": at.isoformat(), "id": str(row_id)}).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode_cursor(cursor: str | None) -> tuple[datetime, UUID] | None:
    """Opaque keyset cursor: (timestamp, id) of the last row of the previous page."""
    if not cursor:
        return None
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        data = json.loads(base64.urlsafe_b64decode(padded.encode()))
        return datetime.fromisoformat(data["at"]), UUID(data["id"])
    except (binascii.Error, ValueError, KeyError, TypeError, json.JSONDecodeError):
        raise AppError("invalid_cursor", "Invalid cursor", status_code=422) from None


async def audit(
    db: AsyncSession,
    request: Request,
    actor: AdminActor,
    action: AdminAuditAction,
    *,
    target_user_id: UUID | None = None,
    target_type: str | None = None,
    target_id: str | None = None,
    reason: AdminReason | None = None,
    note: str | None = None,
    outcome: AdminAuditOutcome = AdminAuditOutcome.SUCCEEDED,
    details: dict[str, Any] | None = None,
) -> UUID:
    row = await audit_events.record(
        db,
        action=action,
        admin_user_id=actor.user.id,
        target_user_id=target_user_id,
        target_type=target_type,
        target_id=target_id,
        reason=reason,
        note=note,
        outcome=outcome,
        details=details,
        request_id=request_id(request),
    )
    return row.id
