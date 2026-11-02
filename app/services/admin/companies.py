from __future__ import annotations

import base64

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.admin_audit import AdminAuditAction, AdminAuditOutcome, AdminReason
from app.core.admin_auth import AdminActor
from app.core.arq_pool import get_arq_pool
from app.core.errors import AppError
from app.db.admin import audit_events
from app.models.company import Company
from app.models.research_run import ResearchRun
from app.schemas.admin.phase3 import (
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
    statement = (
        select(
            Company.domain,
            func.count(func.distinct(Company.id)),
            func.max(ResearchRun.created_at),
        )
        .outerjoin(ResearchRun, ResearchRun.company_id == Company.id)
        .group_by(Company.domain)
        .order_by(Company.domain)
        .limit(limit + 1)
    )
    if query:
        escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        statement = statement.where(Company.domain.ilike(f"{escaped}%", escape="\\"))
    if cursor:
        statement = statement.where(Company.domain > _decode_cursor(cursor))
    rows = await db.execute(statement)
    items = list(rows)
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
            AdminGlobalCompanyItem(domain=domain, saved_by_count=int(count), last_research_at=last)
            for domain, count, last in page
        ],
        next_cursor=_encode_cursor(page[-1][0]) if extra and page else None,
    )


async def local_detail(
    db: AsyncSession, *, actor: AdminActor, request_id: str | None, domain: str
) -> AdminGlobalCompanyDetail | None:
    row = (
        await db.execute(
            select(
                Company.domain,
                func.count(func.distinct(Company.id)),
                func.max(ResearchRun.created_at),
            )
            .outerjoin(ResearchRun, ResearchRun.company_id == Company.id)
            .where(Company.domain == domain)
            .group_by(Company.domain)
        )
    ).one_or_none()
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
        domain=row[0], saved_by_count=int(row[1]), last_research_at=row[2]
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
    company = await db.scalar(
        select(Company)
        .where(Company.domain == domain)
        .order_by(Company.updated_at.desc(), Company.id.desc())
        .limit(1)
    )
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
