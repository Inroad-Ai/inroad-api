from __future__ import annotations

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.admin_audit import AdminAuditAction
from app.core.admin_auth import AdminActor
from app.core.admin_permissions import AdminPermission, has_permission
from app.db.admin import audit_events
from app.schemas.admin.audit import AdminAuditEventOut, AdminAuditPage
from app.services.admin.pagination import decode_cursor, encode_cursor


async def list_audit_events(
    db: AsyncSession,
    *,
    actor: AdminActor,
    request_id: str | None,
    admin_user_id: UUID | None,
    action: str | None,
    target_user_id: UUID | None,
    email: str | None = None,
    cursor: str | None,
    limit: int,
) -> AdminAuditPage:
    # Only owners can see the complete administrative trail.  Other roles
    # are deliberately restricted to their own events even if they provide a
    # different administrator id in the query string.
    can_read_all = has_permission(actor.user.role, AdminPermission.AUDIT_READ_ALL)
    scoped_admin_id = admin_user_id if can_read_all else actor.user.id
    normalized_email = email.strip().lower() if email else None
    email_admin_user_id, email_target_user_id = (
        await audit_events.resolve_email_ids(db, email=normalized_email)
        if normalized_email
        else (None, None)
    )
    rows = await audit_events.list_page(
        db,
        admin_user_id=scoped_admin_id,
        action=action,
        target_user_id=target_user_id,
        email_admin_user_id=email_admin_user_id,
        email_target_user_id=email_target_user_id,
        email_filter_active=normalized_email is not None,
        before=decode_cursor(cursor) if cursor else None,
        limit=limit,
    )
    page, extra = rows[:limit], len(rows) > limit
    admin_emails, target_emails = await audit_events.email_labels(
        db,
        admin_user_ids={row.admin_user_id for row in page if row.admin_user_id is not None},
        target_user_ids={row.target_user_id for row in page if row.target_user_id is not None},
    )
    await audit_events.record(
        db,
        action=AdminAuditAction.AUDIT_VIEW,
        admin_user_id=actor.user.id,
        details={
            "scope": (
                "email_filtered"
                if normalized_email
                else "admin_filtered"
                if can_read_all and admin_user_id is not None
                else "all"
                if can_read_all
                else "own"
            )
        },
        request_id=request_id,
    )
    await db.commit()
    return AdminAuditPage(
        items=[
            AdminAuditEventOut(
                id=row.id,
                created_at=row.created_at,
                admin_user_id=row.admin_user_id,
                admin_email=admin_emails.get(row.admin_user_id) if row.admin_user_id else None,
                action=row.action,
                target_type=row.target_type,
                target_id=row.target_id,
                target_user_id=row.target_user_id,
                target_user_email=(
                    target_emails.get(row.target_user_id) if row.target_user_id else None
                ),
                reason=row.reason,
                note=row.note,
                outcome=row.outcome,
                details=row.details,
                request_id=row.request_id,
            )
            for row in page
        ],
        next_cursor=encode_cursor(page[-1].created_at, page[-1].id) if extra and page else None,
    )
