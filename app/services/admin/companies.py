from __future__ import annotations

import base64

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.admin_audit import AdminAuditAction, AdminAuditOutcome, AdminReason
from app.core.admin_auth import AdminActor
from app.core.arq_pool import get_arq_pool
from app.core.errors import AppError
from app.db.admin import audit_events
from app.db.admin import companies as companies_db
from app.schemas.admin.companies import (
    AdminGlobalCompanyDetail,
    AdminGlobalCompanyItem,
    AdminGlobalCompanyPage,
)
from app.services.admin.slack_notify import notify
from app.services.research_jobs import start as start_research


async def list_companies(
    db: AsyncSession,
    *,
    actor: AdminActor,
    request_id: str | None,
    query: str | None,
    cursor: str | None,
    limit: int,
) -> AdminGlobalCompanyPage:
    items = await companies_db.list_domains_page(
        db,
        query=query,
        after_domain=_decode_cursor(cursor) if cursor else None,
        limit=limit,
    )
    page, extra = items[:limit], len(items) > limit
    await audit_events.record(
        db,
        action=AdminAuditAction.COMPANIES_VIEW,
        admin_user_id=actor.user.id,
        details={"operation": "list", "query": bool(query)},
        request_id=request_id,
    )
    await db.commit()
    return AdminGlobalCompanyPage(
        items=[
            AdminGlobalCompanyItem(
                domain=item.domain,
                saved_by_count=item.saved_by_count,
                last_research_at=item.last_research_at,
            )
            for item in page
        ],
        next_cursor=_encode_cursor(page[-1].domain) if extra and page else None,
    )


async def local_detail(
    db: AsyncSession, *, actor: AdminActor, request_id: str | None, domain: str
) -> AdminGlobalCompanyDetail | None:
    row = await companies_db.domain_summary(db, domain=domain)
    if row is None:
        return None
    await audit_events.record(
        db,
        action=AdminAuditAction.COMPANIES_VIEW,
        admin_user_id=actor.user.id,
        target_type="company",
        target_id=domain,
        details={"operation": "detail"},
        request_id=request_id,
    )
    await db.commit()
    return AdminGlobalCompanyDetail(
        domain=row.domain, saved_by_count=row.saved_by_count, last_research_at=row.last_research_at
    )


def _encode_cursor(domain: str) -> str:
    return base64.urlsafe_b64encode(domain.encode()).decode().rstrip("=")


def _decode_cursor(cursor: str) -> str:
    try:
        return base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)).decode()
    except (UnicodeDecodeError, ValueError) as exc:
        raise AppError(
            "invalid_cursor", "The cursor is not one this API issued", status_code=422
        ) from exc


async def rerun_research(
    db: AsyncSession,
    *,
    actor: AdminActor,
    domain: str,
    reason: AdminReason,
    note: str | None,
    request_id: str | None,
) -> str:
    """Queue a forced refresh through the normal user-scoped research path."""
    company = await companies_db.latest_saved_company(db, domain=domain)
    if company is None:
        raise AppError("admin_company_not_found", "Company was not found", status_code=404)
    await audit_events.record(
        db,
        action=AdminAuditAction.COMPANIES_RERUN_RESEARCH,
        admin_user_id=actor.user.id,
        target_user_id=company.user_id,
        target_type="company",
        target_id=domain,
        reason=reason,
        note=note,
        request_id=request_id,
        details={"operation": "rerun_research"},
    )
    await db.commit()
    try:
        ticket = await start_research(
            get_arq_pool(), user_id=company.user_id, domain=domain, refresh=True
        )
    except Exception as exc:
        await audit_events.record(
            db,
            action=AdminAuditAction.COMPANIES_RERUN_RESEARCH,
            admin_user_id=actor.user.id,
            target_user_id=company.user_id,
            target_type="company",
            target_id=domain,
            reason=reason,
            outcome=AdminAuditOutcome.FAILED,
            details={
                "operation": "rerun_research",
                "error_code": type(exc).__name__.lower()[:64],
            },
        )
        await db.commit()
        raise AppError(
            "queue_unavailable", "Research could not be queued.", status_code=503
        ) from None
    await notify("Inroad admin action completed: companies.rerun_research.")
    return ticket.request_id
