"""HTTP routes of the admin panel, all under /admin/panel.

HTTP only: parse, check the permission, call a service, audit what was read.
Writes also need the per-staff write rate limit.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Body, Depends, Path, Query, Request, Response
from pydantic import AfterValidator
from pydantic_core import PydanticCustomError
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin_panel import (
    access,
    actions,
    ai_usage,
    health,
    outreach,
    overview,
    reads,
    runs,
    scheduled,
    users,
)
from app.admin_panel.access import MAX_PAGE, audit, can
from app.admin_panel.schemas import (
    ActionResult,
    AiUsageResponse,
    AuditPage,
    CompaniesPage,
    CompanyDetail,
    CompanyDirectory,
    ConnectionsResponse,
    ExploreResponse,
    ExportCreated,
    FailureGroups,
    FeedRebuildResponse,
    GoalDiagnostics,
    GoalItem,
    HealthResponse,
    JobsResponse,
    LearningSummary,
    MessagesPage,
    NotificationsResponse,
    OnboardingStatus,
    OperationResponse,
    OutreachDecisions,
    OutreachOverview,
    OutreachPauseRequest,
    OutreachPauseRow,
    OverviewResponse,
    PeoplePage,
    RetryRequest,
    RevealResponse,
    RunDetail,
    RunEvidence,
    RunsPage,
    SensitiveRequest,
    SourcesResponse,
    StaffInvite,
    StaffRow,
    StaffUpdate,
    TodayState,
    UserSearchResponse,
    UserSummary,
)
from app.core.admin_audit import AdminAuditAction
from app.core.admin_auth import AdminActor, require_admin_write
from app.core.admin_permissions import AdminPermission
from app.core.errors import AppError
from app.db.session import get_db

router = APIRouter(prefix="/admin/panel", tags=["admin-panel"])

Db = Annotated[AsyncSession, Depends(get_db)]


def _window_days(value: int) -> int:
    if value not in (7, 30, 90):
        raise PydanticCustomError("window_days", "Use 7, 30 or 90")
    return value


# A query string is text: Literal[7, 30, 90] never matches "30", so check the number instead.
Days = Annotated[int, Query(), AfterValidator(_window_days)]
Cursor = Annotated[str | None, Query(max_length=200)]
Limit = Annotated[int, Query(ge=1, le=MAX_PAGE)]
_DOMAIN = r"^[^\s/?#,]{3,253}$"


async def _viewed(
    db: AsyncSession,
    request: Request,
    actor: AdminActor,
    action: AdminAuditAction,
    *,
    user_id: UUID | None = None,
    target_type: str | None = None,
    target_id: str | None = None,
    **details: Any,
) -> None:
    await audit(
        db,
        request,
        actor,
        action,
        target_user_id=user_id,
        target_type=target_type,
        target_id=target_id,
        details={k: v for k, v in details.items() if v is not None},
    )
    await db.commit()


# ---------- overview and health ----------


@router.get("/overview", response_model=OverviewResponse)
async def get_overview(
    request: Request,
    db: Db,
    days: Days = 30,
    journey: Annotated[str | None, Query(max_length=40)] = None,
    actor: AdminActor = Depends(access.stats_read),
) -> OverviewResponse:
    result = await overview.read(db, days=days, journey=journey)
    await _viewed(db, request, actor, AdminAuditAction.STATS_VIEW, page="overview", days=days)
    return result


@router.get("/health", response_model=HealthResponse)
async def get_health(
    request: Request, db: Db, actor: AdminActor = Depends(access.health_read)
) -> HealthResponse:
    return await health.read(db)


@router.post("/health/incidents/{service}/responder", response_model=ActionResult)
async def set_responder(
    request: Request,
    db: Db,
    service: Annotated[
        Literal["inroad-api", "inroad-sourcing", "inroad-intelligence", "inroad-agents"], Path()
    ],
    body: SensitiveRequest,
    actor: AdminActor = Depends(access.rebuild_feed),
    _limit: AdminActor = Depends(require_admin_write),
) -> ActionResult:
    await health.set_responder(service, actor.user.email)
    event = await audit(
        db,
        request,
        actor,
        AdminAuditAction.HEALTH_RESPONDER,
        target_type="incident",
        target_id=service,
        reason=body.reason,
        note=body.note,
        details={"case_reference": body.case_reference, "responder": "self"},
    )
    await db.commit()
    return ActionResult(ok=True, audit_event_id=event, detail="You are the responder.")


# ---------- users ----------


@router.get("/users", response_model=UserSearchResponse)
async def search_users(
    request: Request,
    response: Response,
    db: Db,
    q: Annotated[str, Query(max_length=254)] = "",
    cursor: Cursor = None,
    limit: Limit = 25,
    actor: AdminActor = Depends(access.users_read),
) -> UserSearchResponse:
    response.headers["Cache-Control"] = "no-store"
    allow_email = can(actor, AdminPermission.USERS_LOOKUP_EMAIL)
    reveal_email = can(actor, AdminPermission.USERS_REVEAL_PII)
    result = await users.search(
        db,
        q=q,
        allow_email=allow_email,
        cursor=cursor,
        limit=limit,
        reveal_email=reveal_email,
    )
    # The query itself is not stored: it may be part of an email address.
    await _viewed(
        db,
        request,
        actor,
        AdminAuditAction.USERS_SEARCH,
        results=len(result.items),
        user_ids=[str(item.id) for item in result.items],
        identity_fields=["email"] if reveal_email else [],
    )
    return result


@router.get("/users/{user_id}", response_model=UserSummary)
async def get_user(
    request: Request,
    response: Response,
    db: Db,
    user_id: UUID,
    actor: AdminActor = Depends(access.users_read),
) -> UserSummary:
    response.headers["Cache-Control"] = "no-store"
    reveal_email = can(actor, AdminPermission.USERS_REVEAL_PII)
    result = await users.summary(db, user_id, reveal_email=reveal_email)
    await _viewed(
        db,
        request,
        actor,
        AdminAuditAction.USERS_VIEW,
        user_id=user_id,
        tab="summary",
        identity_fields=["email"] if reveal_email else [],
    )
    return result


@router.post("/users/{user_id}/reveal", response_model=RevealResponse)
async def reveal_user(
    request: Request,
    db: Db,
    user_id: UUID,
    body: SensitiveRequest,
    actor: AdminActor = Depends(access.reveal_pii),
) -> RevealResponse:
    email, name = await users.reveal(db, user_id)
    await audit(
        db,
        request,
        actor,
        AdminAuditAction.USERS_REVEAL_PII,
        target_user_id=user_id,
        reason=body.reason,
        note=body.note,
        details={"case_reference": body.case_reference, "fields": ["email", "name"]},
    )
    await db.commit()
    return RevealResponse(email=email, name=name)


def _tab(name: str):  # type: ignore[no-untyped-def]
    async def record(
        db: AsyncSession, request: Request, actor: AdminActor, user_id: UUID, **extra: Any
    ) -> None:
        await _viewed(
            db, request, actor, AdminAuditAction.USERS_VIEW, user_id=user_id, tab=name, **extra
        )

    return record


@router.get("/users/{user_id}/onboarding", response_model=OnboardingStatus)
async def get_onboarding(
    request: Request, db: Db, user_id: UUID, actor: AdminActor = Depends(access.users_read)
) -> OnboardingStatus:
    result = await users.onboarding(db, user_id)
    await _tab("onboarding")(db, request, actor, user_id)
    return result


@router.get("/users/{user_id}/goals", response_model=list[GoalItem])
async def get_goals(
    request: Request, db: Db, user_id: UUID, actor: AdminActor = Depends(access.users_read)
) -> list[GoalItem]:
    result = await users.goals(db, user_id)
    await _tab("goals")(db, request, actor, user_id)
    return result


@router.get("/users/{user_id}/goals/{goal_id}/diagnostics", response_model=GoalDiagnostics)
async def get_goal_diagnostics(
    request: Request,
    db: Db,
    user_id: UUID,
    goal_id: UUID,
    actor: AdminActor = Depends(access.users_read),
) -> GoalDiagnostics:
    result = await users.diagnostics(db, user_id, goal_id)
    await _tab("goal_diagnostics")(db, request, actor, user_id, goal_id=str(goal_id))
    return result


@router.get("/users/{user_id}/companies", response_model=CompaniesPage)
async def get_companies(
    request: Request,
    db: Db,
    user_id: UUID,
    goal_id: UUID | None = None,
    cursor: Cursor = None,
    limit: Limit = 50,
    actor: AdminActor = Depends(access.users_read),
) -> CompaniesPage:
    result = await users.companies(db, user_id, goal_id, cursor, limit)
    await _tab("companies")(db, request, actor, user_id, goal_id=str(goal_id) if goal_id else None)
    return result


@router.get("/users/{user_id}/people", response_model=PeoplePage)
async def get_people(
    request: Request,
    db: Db,
    user_id: UUID,
    goal_id: UUID | None = None,
    cursor: Cursor = None,
    limit: Limit = 50,
    actor: AdminActor = Depends(access.users_read),
) -> PeoplePage:
    result = await users.people(db, user_id, goal_id, cursor, limit)
    await _tab("people")(db, request, actor, user_id, goal_id=str(goal_id) if goal_id else None)
    return result


@router.get("/users/{user_id}/today", response_model=TodayState)
async def get_today(
    request: Request, db: Db, user_id: UUID, actor: AdminActor = Depends(access.users_read)
) -> TodayState:
    result = await users.today(db, user_id)
    await _tab("today")(db, request, actor, user_id)
    return result


@router.get("/users/{user_id}/messages", response_model=MessagesPage)
async def get_messages(
    request: Request,
    db: Db,
    user_id: UUID,
    goal_id: UUID | None = None,
    cursor: Cursor = None,
    limit: Limit = 50,
    actor: AdminActor = Depends(access.users_read),
) -> MessagesPage:
    result = await users.messages(db, user_id, goal_id, cursor, limit)
    await _tab("messages")(db, request, actor, user_id)
    return result


@router.get("/users/{user_id}/outreach/{draft_id}/decisions", response_model=OutreachDecisions)
async def get_decisions(
    request: Request,
    db: Db,
    user_id: UUID,
    draft_id: UUID,
    actor: AdminActor = Depends(access.users_read),
) -> OutreachDecisions:
    result = await outreach.decisions(db, user_id, draft_id)
    await _viewed(
        db,
        request,
        actor,
        AdminAuditAction.OUTREACH_VIEW,
        user_id=user_id,
        target_type="outreach_draft",
        target_id=str(draft_id),
    )
    return result


@router.get("/users/{user_id}/connections", response_model=ConnectionsResponse)
async def get_connections(
    request: Request, db: Db, user_id: UUID, actor: AdminActor = Depends(access.users_read)
) -> ConnectionsResponse:
    result = await users.connections(db, user_id)
    await _tab("connections")(db, request, actor, user_id)
    return result


@router.get("/users/{user_id}/learning", response_model=LearningSummary)
async def get_learning(
    request: Request, db: Db, user_id: UUID, actor: AdminActor = Depends(access.users_read)
) -> LearningSummary:
    if await users.panel_db.get_user(db, user_id) is None:
        raise AppError("user_not_found", "Account not found", status_code=404)
    result = await users.learning(db, user_id)
    await _tab("learning")(db, request, actor, user_id)
    return result


@router.get("/users/{user_id}/notifications", response_model=NotificationsResponse)
async def get_notifications(
    request: Request,
    db: Db,
    user_id: UUID,
    cursor: Cursor = None,
    limit: Limit = 50,
    actor: AdminActor = Depends(access.users_read),
) -> NotificationsResponse:
    result = await users.notifications(db, user_id, cursor, limit)
    await _tab("notifications")(db, request, actor, user_id)
    return result


@router.get("/users/{user_id}/audit", response_model=AuditPage)
async def get_user_audit(
    db: Db,
    user_id: UUID,
    cursor: Cursor = None,
    limit: Limit = 50,
    actor: AdminActor = Depends(access.users_read),
) -> AuditPage:
    return await reads.audit_page(
        db,
        scope_all=can(actor, AdminPermission.AUDIT_READ_ALL),
        actor_id=actor.user.id,
        action=None,
        target_user_id=user_id,
        request_id=None,
        cursor=cursor,
        limit=limit,
    )


# ---------- user lifecycle ----------


@router.post("/users/{user_id}/force-logout", response_model=ActionResult)
async def post_force_logout(
    request: Request,
    db: Db,
    user_id: UUID,
    body: SensitiveRequest,
    actor: AdminActor = Depends(access.force_logout),
    _limit: AdminActor = Depends(require_admin_write),
) -> ActionResult:
    return await actions.force_logout(db, request, actor, user_id, body)


@router.post("/users/{user_id}/disable", response_model=ActionResult)
async def post_disable(
    request: Request,
    db: Db,
    user_id: UUID,
    body: SensitiveRequest,
    actor: AdminActor = Depends(access.disable_user),
    _limit: AdminActor = Depends(require_admin_write),
) -> ActionResult:
    return await actions.set_disabled(db, request, actor, user_id, body, disabled=True)


@router.post("/users/{user_id}/enable", response_model=ActionResult)
async def post_enable(
    request: Request,
    db: Db,
    user_id: UUID,
    body: SensitiveRequest,
    actor: AdminActor = Depends(access.enable_user),
    _limit: AdminActor = Depends(require_admin_write),
) -> ActionResult:
    return await actions.set_disabled(db, request, actor, user_id, body, disabled=False)


@router.post("/users/{user_id}/mark-verified", response_model=ActionResult)
async def post_mark_verified(
    request: Request,
    db: Db,
    user_id: UUID,
    body: SensitiveRequest,
    actor: AdminActor = Depends(access.mark_verified),
    _limit: AdminActor = Depends(require_admin_write),
) -> ActionResult:
    return await actions.mark_verified(db, request, actor, user_id, body)


@router.post("/users/{user_id}/export", response_model=ExportCreated, status_code=201)
async def post_export(
    request: Request,
    db: Db,
    user_id: UUID,
    body: SensitiveRequest,
    actor: AdminActor = Depends(access.export_user),
    _limit: AdminActor = Depends(require_admin_write),
) -> ExportCreated:
    return await actions.create_export(db, request, actor, user_id, body)


@router.post("/exports/redeem")
async def post_redeem_export(
    request: Request,
    db: Db,
    download_token: Annotated[str, Body(embed=True, min_length=20, max_length=100)],
    actor: AdminActor = Depends(access.export_user),
    _limit: AdminActor = Depends(require_admin_write),
) -> dict[str, Any]:
    return await actions.redeem_export(db, request, actor, download_token)


# ---------- runs and jobs ----------


@router.get("/scheduled-jobs", response_model=scheduled.ScheduledJobsResponse)
async def scheduled_jobs(
    request: Request, db: Db, actor: AdminActor = Depends(access.runs_read)
) -> scheduled.ScheduledJobsResponse:
    result = await scheduled.overview(db)
    await _viewed(db, request, actor, AdminAuditAction.RUNS_VIEW, page="scheduled_jobs")
    return result


@router.get("/runs", response_model=RunsPage)
async def list_runs(
    request: Request,
    db: Db,
    user_id: UUID | None = None,
    goal_id: UUID | None = None,
    kind: Annotated[str | None, Query(max_length=60)] = None,
    status: Literal["pending", "running", "completed", "failed"] | None = None,
    error_code: Annotated[str | None, Query(max_length=80)] = None,
    days: Annotated[
        int | None, Query(), AfterValidator(lambda v: v if v is None else _window_days(v))
    ] = None,
    cursor: Cursor = None,
    limit: Limit = 50,
    actor: AdminActor = Depends(access.runs_read),
) -> RunsPage:
    result = await runs.page(
        db,
        user_id=user_id,
        goal_id=goal_id,
        kind=kind,
        status=status,
        error_code=error_code,
        days=days,
        cursor=cursor,
        limit=limit,
    )
    await _viewed(db, request, actor, AdminAuditAction.RUNS_VIEW, user_id=user_id, page="runs")
    return result


@router.get("/runs/{run_id}", response_model=RunDetail)
async def get_run(
    request: Request, db: Db, run_id: UUID, actor: AdminActor = Depends(access.runs_read)
) -> RunDetail:
    result = await runs.detail(db, run_id)
    await _viewed(
        db,
        request,
        actor,
        AdminAuditAction.RUNS_VIEW,
        user_id=result.run.user_id,
        target_type="pipeline_run",
        target_id=str(run_id),
    )
    return result


@router.get("/runs/{run_id}/evidence", response_model=RunEvidence)
async def get_run_evidence(
    request: Request, db: Db, run_id: UUID, actor: AdminActor = Depends(access.runs_read)
) -> RunEvidence:
    result = await runs.evidence(db, run_id)
    await _viewed(
        db,
        request,
        actor,
        AdminAuditAction.RUNS_VIEW,
        target_type="pipeline_run_evidence",
        target_id=str(run_id),
    )
    return result


@router.post("/runs/{run_id}/retry", response_model=OperationResponse, status_code=202)
async def post_retry(
    request: Request,
    db: Db,
    run_id: UUID,
    body: RetryRequest,
    actor: AdminActor = Depends(access.retry_runs),
    _limit: AdminActor = Depends(require_admin_write),
) -> OperationResponse:
    return await actions.retry(db, request, actor, run_id, body)


@router.get("/operations/{operation_id}", response_model=OperationResponse)
async def get_operation(
    db: Db, operation_id: UUID, actor: AdminActor = Depends(access.runs_read)
) -> OperationResponse:
    return await actions.get_operation(db, operation_id, actor)


@router.get("/failures", response_model=FailureGroups)
async def get_failures(
    request: Request, db: Db, days: Days = 7, actor: AdminActor = Depends(access.runs_read)
) -> FailureGroups:
    result = await runs.failures(db, days)
    await _viewed(db, request, actor, AdminAuditAction.FAILURES_VIEW, days=days)
    return result


@router.get("/jobs", response_model=JobsResponse)
async def get_jobs(
    request: Request,
    db: Db,
    days: Days = 7,
    function: Annotated[str | None, Query(max_length=80)] = None,
    status: Literal["running", "succeeded", "failed", "unknown"] | None = None,
    limit: Limit = 50,
    is_cron: bool | None = None,
    actor: AdminActor = Depends(access.runs_read),
) -> JobsResponse:
    return await runs.jobs(
        db, days=days, function=function, status=status, limit=limit, is_cron=is_cron
    )


# ---------- outreach ----------


@router.get("/outreach", response_model=OutreachOverview)
async def get_outreach(
    request: Request, db: Db, days: Days = 7, actor: AdminActor = Depends(access.users_read)
) -> OutreachOverview:
    result = await outreach.overview(db, days)
    await _viewed(db, request, actor, AdminAuditAction.OUTREACH_VIEW, page="outreach", days=days)
    return result


@router.post("/outreach/pauses", response_model=OutreachPauseRow, status_code=201)
async def post_pause(
    request: Request,
    db: Db,
    body: OutreachPauseRequest,
    actor: AdminActor = Depends(access.pause_outreach),
    _limit: AdminActor = Depends(require_admin_write),
) -> OutreachPauseRow:
    return outreach.pause_row(await actions.pause_outreach(db, request, actor, body))


@router.post("/outreach/pauses/{pause_id}/lift", response_model=OutreachPauseRow)
async def post_lift_pause(
    request: Request,
    db: Db,
    pause_id: UUID,
    body: SensitiveRequest,
    actor: AdminActor = Depends(access.pause_outreach),
    _limit: AdminActor = Depends(require_admin_write),
) -> OutreachPauseRow:
    return outreach.pause_row(await actions.lift_pause(db, request, actor, pause_id, body))


# ---------- companies, sources, intelligence ----------


@router.get("/companies", response_model=CompanyDirectory)
async def get_company_directory(
    request: Request,
    db: Db,
    q: Annotated[str | None, Query(min_length=2, max_length=100)] = None,
    cursor: Cursor = None,
    limit: Limit = 25,
    actor: AdminActor = Depends(access.companies_read),
) -> CompanyDirectory:
    result = await reads.companies(db, q=q, cursor=cursor, limit=limit)
    await _viewed(db, request, actor, AdminAuditAction.COMPANIES_VIEW, page="directory")
    return result


@router.get("/companies/{domain}", response_model=CompanyDetail)
async def get_company(
    request: Request,
    db: Db,
    domain: Annotated[str, Path(pattern=_DOMAIN)],
    actor: AdminActor = Depends(access.companies_read),
) -> CompanyDetail:
    result = await reads.company(db, domain.lower())
    await _viewed(
        db, request, actor, AdminAuditAction.COMPANIES_VIEW, target_type="domain", target_id=domain
    )
    return result


@router.get("/sources", response_model=SourcesResponse)
async def get_sources(
    request: Request, db: Db, actor: AdminActor = Depends(access.sourcing_read)
) -> SourcesResponse:
    result = await reads.sources()
    await _viewed(db, request, actor, AdminAuditAction.SOURCING_VIEW, page="sources")
    return result


@router.post("/intelligence/rebuild", response_model=FeedRebuildResponse, status_code=202)
async def post_rebuild_feed(
    request: Request,
    db: Db,
    body: SensitiveRequest,
    actor: AdminActor = Depends(access.rebuild_feed),
    _limit: AdminActor = Depends(require_admin_write),
) -> FeedRebuildResponse:
    return await actions.rebuild_feed(db, request, actor, body)


# ---------- AI usage ----------


@router.get("/ai-usage", response_model=AiUsageResponse)
async def get_ai_usage(
    request: Request, db: Db, days: Days = 30, actor: AdminActor = Depends(access.ai_usage_read)
) -> AiUsageResponse:
    result = await ai_usage.read(db, days)
    await _viewed(db, request, actor, AdminAuditAction.AI_USAGE_VIEW, days=days)
    return result


# ---------- audit and staff ----------


@router.get("/audit", response_model=AuditPage)
async def get_audit(
    request: Request,
    db: Db,
    action: Annotated[str | None, Query(max_length=60)] = None,
    target_user_id: UUID | None = None,
    request_id: Annotated[str | None, Query(max_length=64)] = None,
    cursor: Cursor = None,
    limit: Limit = 50,
    actor: AdminActor = Depends(access.audit_read_own),
) -> AuditPage:
    scope_all = can(actor, AdminPermission.AUDIT_READ_ALL)
    result = await reads.audit_page(
        db,
        scope_all=scope_all,
        actor_id=actor.user.id,
        action=action,
        target_user_id=target_user_id,
        request_id=request_id,
        cursor=cursor,
        limit=limit,
    )
    await _viewed(db, request, actor, AdminAuditAction.AUDIT_VIEW, scope=result.scope)
    return result


@router.get("/staff", response_model=list[StaffRow])
async def get_staff(db: Db, actor: AdminActor = Depends(access.manage_admins)) -> list[StaffRow]:
    return await reads.staff(db)


@router.post("/staff", response_model=ActionResult, status_code=201)
async def post_staff(
    request: Request,
    db: Db,
    body: StaffInvite,
    actor: AdminActor = Depends(access.manage_admins),
    _limit: AdminActor = Depends(require_admin_write),
) -> ActionResult:
    return await actions.invite(db, request, actor, body)


@router.patch("/staff/{admin_id}", response_model=ActionResult)
async def patch_staff(
    request: Request,
    db: Db,
    admin_id: UUID,
    body: StaffUpdate,
    actor: AdminActor = Depends(access.manage_admins),
    _limit: AdminActor = Depends(require_admin_write),
) -> ActionResult:
    return await actions.update_staff(db, request, actor, admin_id, body)


@router.post("/staff/{admin_id}/revoke-sessions", response_model=ActionResult)
async def post_revoke_staff(
    request: Request,
    db: Db,
    admin_id: UUID,
    body: SensitiveRequest,
    actor: AdminActor = Depends(access.manage_admins),
    _limit: AdminActor = Depends(require_admin_write),
) -> ActionResult:
    return await actions.revoke_staff_sessions(db, request, actor, admin_id, body)


@router.get("/explore", response_model=ExploreResponse)
async def get_explore(
    request: Request,
    db: Db,
    q: Annotated[str | None, Query(max_length=100)] = None,
    cursor: Annotated[str | None, Query(max_length=200)] = None,
    limit: Limit = 50,
    actor: AdminActor = Depends(access.sourcing_read),
) -> ExploreResponse:
    result = await reads.explore(db, q=q, cursor=cursor, limit=limit)
    await _viewed(db, request, actor, AdminAuditAction.SOURCING_VIEW, page="explore")
    return result
