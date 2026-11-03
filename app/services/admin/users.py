"""Administrator user read views and the narrowly audited PII reveal flow."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.admin_audit import AdminAuditAction
from app.core.admin_auth import AdminActor
from app.core.errors import AppError
from app.db.admin import audit_events
from app.db.admin import llm_usage as llm_usage_db
from app.db.admin import users as users_db
from app.models.user import User
from app.schemas.admin.users import (
    AdminCompanyItem,
    AdminCompanyPage,
    AdminConnectionItem,
    AdminConnectionPage,
    AdminLLMAssignmentItem,
    AdminLLMAssignmentPage,
    AdminLLMUsageEventItem,
    AdminLLMUsageTotals,
    AdminNotificationItem,
    AdminNotificationPage,
    AdminOutreachItem,
    AdminOutreachPage,
    AdminPersonItem,
    AdminPersonPage,
    AdminProfileOut,
    AdminUserDetail,
    AdminUserListItem,
    AdminUserListPage,
    MaskedValue,
    RevealUserFieldIn,
    RevealUserFieldOut,
)
from app.services.admin.masking import mask_email, mask_phone, mask_text
from app.services.admin.pagination import decode_cursor, encode_cursor
from app.services.admin.slack_notify import notify

_USER_NOT_FOUND = AppError("admin_user_not_found", "User was not found", status_code=404)


async def _audit_view(
    db: AsyncSession,
    *,
    actor: AdminActor,
    request_id: str | None,
    target_user_id: UUID | None = None,
    operation: str,
) -> None:
    await audit_events.record(
        db,
        action=AdminAuditAction.USERS_VIEW,
        admin_user_id=actor.user.id,
        target_user_id=target_user_id,
        target_type="user" if target_user_id else None,
        target_id=str(target_user_id) if target_user_id else None,
        details={"operation": operation},
        request_id=request_id,
    )


def _list_item(row: User) -> AdminUserListItem:
    if row.disabled_at is not None:
        status = "disabled"
    elif row.email_verified:
        status = "active"
    else:
        status = "unverified"
    return AdminUserListItem(
        id=row.id,
        email=MaskedValue(masked=mask_email(row.email) or "***"),
        status=status,
        created_at=row.created_at,
    )


async def list_users(
    db: AsyncSession,
    *,
    actor: AdminActor,
    request_id: str | None,
    query: str | None,
    status: str | None,
    created_from: datetime | None,
    created_to: datetime | None,
    cursor: str | None,
    limit: int,
) -> AdminUserListPage:
    rows = await users_db.list_users_page(
        db,
        query=query,
        status=status,
        created_from=created_from,
        created_to=created_to,
        before=decode_cursor(cursor) if cursor else None,
        limit=limit,
    )
    page, extra = rows[:limit], len(rows) > limit
    await _audit_view(db, actor=actor, request_id=request_id, operation="list")
    await db.commit()
    return AdminUserListPage(
        items=[_list_item(row) for row in page],
        next_cursor=encode_cursor(page[-1].created_at, page[-1].id) if extra and page else None,
    )


async def _require_user(db: AsyncSession, user_id: UUID) -> User:
    row = await users_db.get_user(db, user_id=user_id)
    if row is None:
        raise _USER_NOT_FOUND
    return row


async def get_user_detail(
    db: AsyncSession, *, actor: AdminActor, user_id: UUID, request_id: str | None
) -> AdminUserDetail:
    row = await _require_user(db, user_id)
    company_count, people_count, outreach_count, run_count = await users_db.user_counts(
        db, user_id=user_id
    )
    last_activity_at = await users_db.last_user_activity_at(db, user_id=user_id)
    await _audit_view(
        db, actor=actor, request_id=request_id, target_user_id=user_id, operation="detail"
    )
    await db.commit()
    return AdminUserDetail(
        id=row.id,
        email=MaskedValue(masked=mask_email(row.email) or "***"),
        created_at=row.created_at,
        email_verified=row.email_verified,
        disabled=row.disabled_at is not None,
        last_activity_at=last_activity_at,
        company_count=company_count,
        people_count=people_count,
        outreach_count=outreach_count,
        run_count=run_count,
    )


async def get_profile(
    db: AsyncSession, *, actor: AdminActor, user_id: UUID, request_id: str | None
) -> AdminProfileOut:
    await _require_user(db, user_id)
    row = await users_db.get_profile(db, user_id=user_id)
    await _audit_view(
        db, actor=actor, request_id=request_id, target_user_id=user_id, operation="profile"
    )
    await db.commit()
    if row is None:
        return AdminProfileOut(target_roles=[], work_preference=[], has_resume=False)
    return AdminProfileOut(
        first_name=MaskedValue(masked=mask_text(row.first_name) or "***"),
        last_name=MaskedValue(masked=mask_text(row.last_name) or "***"),
        email=MaskedValue(masked=mask_email(row.email) or "***"),
        phone=MaskedValue(masked=mask_phone(row.phone) or "***"),
        location=MaskedValue(masked=mask_text(row.location) or "***") if row.location else None,
        target_roles=list(row.target_roles),
        work_preference=list(row.work_preference),
        has_resume=row.resume_parsed_json is not None,
    )


async def _items(
    db: AsyncSession, *, actor: AdminActor, user_id: UUID, request_id: str | None, operation: str
) -> None:
    await _require_user(db, user_id)
    await _audit_view(
        db, actor=actor, request_id=request_id, target_user_id=user_id, operation=operation
    )


async def get_companies(
    db: AsyncSession,
    *,
    actor: AdminActor,
    user_id: UUID,
    request_id: str | None,
    cursor: str | None,
    limit: int,
) -> AdminCompanyPage:
    await _items(db, actor=actor, user_id=user_id, request_id=request_id, operation="companies")
    rows = await users_db.list_companies(
        db, user_id=user_id, before=decode_cursor(cursor) if cursor else None, limit=limit
    )
    page, extra = rows[:limit], len(rows) > limit
    items = [
        AdminCompanyItem(
            id=company.id,
            domain=company.domain,
            stage=company.stage,
            is_hiring=company.is_hiring,
            open_roles=company.open_roles,
            research_status=(
                "not_started"
                if research_partial is None
                else "partial"
                if research_partial
                else "complete"
            ),
            created_at=company.created_at,
        )
        for company, research_partial in page
    ]
    await db.commit()
    return AdminCompanyPage(
        items=items,
        next_cursor=(
            encode_cursor(page[-1][0].created_at, page[-1][0].id) if extra and page else None
        ),
    )


async def get_people(
    db: AsyncSession,
    *,
    actor: AdminActor,
    user_id: UUID,
    request_id: str | None,
    cursor: str | None,
    limit: int,
) -> AdminPersonPage:
    await _items(db, actor=actor, user_id=user_id, request_id=request_id, operation="people")
    rows = await users_db.list_people(
        db, user_id=user_id, before=decode_cursor(cursor) if cursor else None, limit=limit
    )
    page, extra = rows[:limit], len(rows) > limit
    await db.commit()
    return AdminPersonPage(
        items=[
            AdminPersonItem(
                id=row.id,
                company_id=row.company_id,
                name=row.name,
                title=row.title,
                role_category=row.role_category,
                stage=row.stage,
                created_at=row.created_at,
            )
            for row in page
        ],
        next_cursor=encode_cursor(page[-1].created_at, page[-1].id) if extra and page else None,
    )


async def get_outreach(
    db: AsyncSession,
    *,
    actor: AdminActor,
    user_id: UUID,
    request_id: str | None,
    cursor: str | None,
    limit: int,
) -> AdminOutreachPage:
    await _items(db, actor=actor, user_id=user_id, request_id=request_id, operation="outreach")
    rows = await users_db.list_outreach(
        db, user_id=user_id, before=decode_cursor(cursor) if cursor else None, limit=limit
    )
    page, extra = rows[:limit], len(rows) > limit
    await db.commit()
    return AdminOutreachPage(
        items=[
            AdminOutreachItem(
                id=row.id,
                person_id=row.person_id,
                channel=row.channel,
                sequence_index=row.sequence_index,
                subject=row.subject,
                sent_at=row.sent_at,
                created_at=row.created_at,
            )
            for row in page
        ],
        next_cursor=encode_cursor(page[-1].created_at, page[-1].id) if extra and page else None,
    )


async def get_connections(
    db: AsyncSession,
    *,
    actor: AdminActor,
    user_id: UUID,
    request_id: str | None,
    cursor: str | None,
    limit: int,
) -> AdminConnectionPage:
    await _items(db, actor=actor, user_id=user_id, request_id=request_id, operation="connections")
    rows = await users_db.list_connections(
        db, user_id=user_id, before=decode_cursor(cursor) if cursor else None, limit=limit
    )
    page, extra = rows[:limit], len(rows) > limit
    await db.commit()
    return AdminConnectionPage(
        items=[
            AdminConnectionItem(
                id=row.id,
                provider=row.provider,
                status=row.status,
                last_validated_at=row.last_validated_at,
                key_on_file=any(
                    (row.encrypted_api_key, row.encrypted_access_token, row.encrypted_refresh_token)
                ),
                created_at=row.created_at,
            )
            for row in page
        ],
        next_cursor=encode_cursor(page[-1].created_at, page[-1].id) if extra and page else None,
    )


async def get_llm_assignments(
    db: AsyncSession,
    *,
    actor: AdminActor,
    user_id: UUID,
    request_id: str | None,
    cursor: str | None,
    usage_cursor: str | None,
    limit: int,
) -> AdminLLMAssignmentPage:
    await _items(db, actor=actor, user_id=user_id, request_id=request_id, operation="llm")
    rows = await users_db.list_llm_assignments(
        db, user_id=user_id, before=decode_cursor(cursor) if cursor else None, limit=limit
    )
    totals = await llm_usage_db.user_summary(db, user_id=user_id)
    recent_rows = await llm_usage_db.list_user_recent(
        db,
        user_id=user_id,
        before=decode_cursor(usage_cursor) if usage_cursor else None,
        limit=limit + 1,
    )
    page, extra = rows[:limit], len(rows) > limit
    recent, recent_extra = recent_rows[:limit], len(recent_rows) > limit
    await db.commit()
    return AdminLLMAssignmentPage(
        items=[
            AdminLLMAssignmentItem(
                id=row.id,
                purpose=row.purpose,
                provider=row.provider,
                model=row.model,
                updated_at=row.updated_at,
                created_at=row.created_at,
            )
            for row in page
        ],
        next_cursor=encode_cursor(page[-1].created_at, page[-1].id) if extra and page else None,
        usage_totals=AdminLLMUsageTotals(**totals),
        recent_usage=[
            AdminLLMUsageEventItem.model_validate(row, from_attributes=True) for row in recent
        ],
        recent_usage_next_cursor=(
            encode_cursor(recent[-1].created_at, recent[-1].id) if recent_extra and recent else None
        ),
    )


async def get_notifications(
    db: AsyncSession,
    *,
    actor: AdminActor,
    user_id: UUID,
    request_id: str | None,
    cursor: str | None,
    limit: int,
) -> AdminNotificationPage:
    await _items(db, actor=actor, user_id=user_id, request_id=request_id, operation="notifications")
    rows = await users_db.list_notifications(
        db, user_id=user_id, before=decode_cursor(cursor) if cursor else None, limit=limit
    )
    page, extra = rows[:limit], len(rows) > limit
    await db.commit()
    return AdminNotificationPage(
        items=[
            AdminNotificationItem(
                id=row.id,
                domain=row.domain,
                kind=row.kind,
                signal_type=row.signal_type,
                title=row.title,
                created_at=row.created_at,
                seen_at=row.seen_at,
                opened_at=row.opened_at,
                researched_at=row.researched_at,
                dismissed_at=row.dismissed_at,
            )
            for row in page
        ],
        next_cursor=encode_cursor(page[-1].created_at, page[-1].id) if extra and page else None,
    )


async def reveal(
    db: AsyncSession,
    *,
    actor: AdminActor,
    user_id: UUID,
    body: RevealUserFieldIn,
    request_id: str | None,
) -> RevealUserFieldOut:
    user = await _require_user(db, user_id)
    value: str | dict[str, object] | None
    if body.field == "email":
        value = user.email
    else:
        profile = await users_db.get_profile(db, user_id=user_id)
        if body.field == "phone":
            value = profile.phone if profile else None
        elif body.field == "resume":
            value = profile.resume_parsed_json if profile else None
        else:
            if body.item_id is None:
                raise AppError(
                    "reveal_item_required", "An outreach draft is required", status_code=422
                )
            draft = await users_db.get_outreach(db, user_id=user_id, draft_id=body.item_id)
            if draft is None:
                raise AppError(
                    "outreach_not_found", "Outreach draft was not found", status_code=404
                )
            value = draft.body
    await audit_events.record(
        db,
        action=AdminAuditAction.USERS_REVEAL_PII,
        admin_user_id=actor.user.id,
        target_user_id=user_id,
        target_type="user",
        target_id=str(user_id),
        reason=body.reason,
        note=body.note,
        details={"field": body.field, "item_id": str(body.item_id) if body.item_id else None},
        request_id=request_id,
    )
    await db.commit()
    await notify("Inroad admin action completed: users.reveal_pii.")
    return RevealUserFieldOut(field=body.field, value=value)
