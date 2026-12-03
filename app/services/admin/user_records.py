"""One user's child collections (companies, people, outreach, connections,
LLM keys and usage, notifications), each read audited."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.admin_auth import AdminActor
from app.db.admin import llm_usage as llm_usage_db
from app.db.admin import users as users_db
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
)
from app.services.admin.pagination import decode_cursor, encode_cursor
from app.services.admin.users import audit_view, require_user


async def _items(
    db: AsyncSession, *, actor: AdminActor, user_id: UUID, request_id: str | None, operation: str
) -> None:
    await require_user(db, user_id)
    await audit_view(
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
                body=row.body,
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
