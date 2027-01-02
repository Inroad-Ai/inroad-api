"""Companies, data sources, the audit trail and staff: reads that combine
this database with the peers' admin endpoints."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.admin_panel import db as panel_db
from app.admin_panel import peers
from app.admin_panel.access import decode_cursor, encode_cursor
from app.admin_panel.schemas import (
    AuditPage,
    AuditRow,
    CompanyDetail,
    CompanyDirectory,
    CompanyDirectoryItem,
    ExploreIndustryRow,
    ExploreRequestRow,
    ExploreResponse,
    PeerState,
    SourcesResponse,
    StaffRow,
    StageShare,
)
from app.db.admin import audit_events


async def companies(
    db: AsyncSession, *, q: str | None, cursor: str | None, limit: int
) -> CompanyDirectory:
    if q:
        body, state = await peers.call(
            "inroad-sourcing",
            "GET",
            "/admin/v1/companies",
            params={"q": q, "cursor": cursor, "limit": limit},
        )
        found = (body or {}).get("items", [])
        next_cursor = (body or {}).get("next_cursor")
    else:
        domains = await panel_db.top_domains(db, limit)
        body, state = (
            await peers.call(
                "inroad-sourcing",
                "GET",
                "/admin/v1/companies",
                params={"domains": ",".join(domains) or None, "limit": limit},
            )
            if domains
            else (
                None,
                PeerState(service="inroad-sourcing", state="ok", checked_at=datetime.now(UTC)),
            )
        )
        known = {item["domain"]: item for item in (body or {}).get("items", [])}
        found = [known.get(d, {"domain": d}) for d in domains]
        next_cursor = None
    usage = await panel_db.domain_usage(db, [item["domain"] for item in found])
    items = [
        CompanyDirectoryItem(
            domain=item["domain"],
            names=item.get("names", [])[:3],
            sources=item.get("sources", [])[:6],
            country=item.get("country"),
            hiring=item.get("hiring"),
            affected_goals=usage.get(item["domain"], (0, 0))[0],
            affected_users=usage.get(item["domain"], (0, 0))[1],
        )
        for item in found
    ]
    return CompanyDirectory(items=items, next_cursor=next_cursor, peer=state)


async def company(db: AsyncSession, domain: str) -> CompanyDetail:
    body, state = await peers.call("inroad-sourcing", "GET", f"/admin/v1/companies/{domain}")
    usage = await panel_db.domain_usage(db, [domain])
    goals, users = usage.get(domain, (0, 0))
    runs, last = await panel_db.domain_research(db, domain)
    return CompanyDetail(
        domain=domain,
        shared=body if isinstance(body, dict) else None,
        peer=state,
        affected_goals=goals,
        affected_users=users,
        stages=[
            StageShare(stage=s, goals=int(n)) for s, n in await panel_db.domain_stages(db, domain)
        ],
        research_runs_here=runs,
        last_researched_at=last,
    )


async def sources() -> SourcesResponse:
    sourcing, s_state = await peers.call("inroad-sourcing", "GET", "/admin/v1/sources")
    intel, i_state = await peers.call("inroad-intelligence", "GET", "/admin/v1/feed")
    return SourcesResponse(sourcing=sourcing, intelligence=intel, peers=[s_state, i_state])


async def audit_page(
    db: AsyncSession,
    *,
    scope_all: bool,
    actor_id: UUID,
    action: str | None,
    target_user_id: UUID | None,
    request_id: str | None,
    cursor: str | None,
    limit: int,
) -> AuditPage:
    rows = await audit_events.list_page(
        db,
        admin_user_id=None if scope_all else actor_id,
        action=action,
        target_user_id=target_user_id,
        request_id=request_id,
        before=decode_cursor(cursor),
        limit=limit,
    )
    page = rows[:limit]
    admins = await audit_events.admin_emails(db, {r.admin_user_id for r in page if r.admin_user_id})
    return AuditPage(
        items=[
            AuditRow(
                id=row.id,
                created_at=row.created_at,
                admin_user_id=row.admin_user_id,
                admin_email=admins.get(row.admin_user_id) if row.admin_user_id else None,
                action=row.action,
                outcome=row.outcome,
                target_user_id=row.target_user_id,
                target_type=row.target_type,
                target_id=row.target_id,
                reason=row.reason,
                case_reference=(row.details or {}).get("case_reference"),
                request_id=row.request_id,
                details={k: v for k, v in (row.details or {}).items() if k != "case_reference"},
            )
            for row in page
        ],
        next_cursor=encode_cursor(page[-1].created_at, page[-1].id) if len(rows) > limit else None,
        scope="all" if scope_all else "own",
    )


async def staff(db: AsyncSession) -> list[StaffRow]:
    return [
        StaffRow(
            id=row.id,
            email=row.email,
            name=row.name,
            role=row.role,
            status=row.status,
            last_login_at=row.last_login_at,
            created_at=row.created_at,
            active_sessions=int(sessions),
        )
        for row, sessions in await panel_db.staff(db)
    ]


async def explore(
    db: AsyncSession, *, q: str | None, cursor: str | None, limit: int
) -> ExploreResponse:
    rows = await panel_db.explore_industries(db, q=q, cursor=cursor, limit=limit)
    page = rows[:limit]
    return ExploreResponse(
        items=[ExploreIndustryRow(**dict(row._mapping)) for row in page],
        next_cursor=page[-1].slug if len(rows) > limit else None,
        requested=[
            ExploreRequestRow(**dict(row._mapping))
            for row in await panel_db.explore_requests(db, limit=limit)
        ],
    )
