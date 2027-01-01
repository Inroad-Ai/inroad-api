"""Account reads with permission-controlled email visibility and linked tabs.
Nothing here returns message bodies, resume text, keys or tokens."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.admin_panel import db as panel_db
from app.admin_panel.access import decode_cursor, encode_cursor, mask_email, mask_name
from app.admin_panel.runs import to_item
from app.admin_panel.schemas import (
    AssignmentRow,
    CompaniesPage,
    CompanyRow,
    ConnectionRow,
    ConnectionsResponse,
    ExclusionItem,
    FailureRef,
    GoalDiagnostics,
    GoalItem,
    LearningSummary,
    MessageRow,
    MessagesPage,
    NotificationRow,
    NotificationsResponse,
    OnboardingStatus,
    PeoplePage,
    PersonRow,
    StageCount,
    TodayState,
    TraceStep,
    UserListItem,
    UserSearchResponse,
    UserSummary,
)
from app.core.errors import AppError
from app.core.settings import settings
from app.models.company import Company
from app.models.goal import Goal
from app.models.outreach_draft import OutreachDraft
from app.models.person import Person
from app.models.pipeline_run import PipelineRun
from app.services.outreach_scheduling import BOUNCED, REPLIED

_NOT_FOUND = AppError("user_not_found", "Account not found", status_code=404)
_GOAL_NOT_FOUND = AppError("goal_not_found", "Goal not found for this account", status_code=404)
_REQUIRED_PROFILE = ("first_name", "last_name", "location", "target_roles")


async def search(
    db: AsyncSession,
    *,
    q: str,
    allow_email: bool,
    cursor: str | None,
    limit: int,
    reveal_email: bool = False,
) -> UserSearchResponse:
    q = q.strip()
    user_id: UUID | None = None
    email_prefix: str | None = None
    if q:
        try:
            user_id = UUID(q)
        except ValueError:
            if not allow_email:
                raise AppError(
                    "email_lookup_denied",
                    "Search by account id; email lookup needs another permission",
                    status_code=403,
                ) from None
            if len(q) < 3:
                raise AppError(
                    "query_too_short", "Type at least 3 characters", status_code=422
                ) from None
            email_prefix = q.lower()
    rows = await panel_db.search_users(
        db, user_id=user_id, email_prefix=email_prefix, before=decode_cursor(cursor), limit=limit
    )
    page = rows[:limit]
    ids = [row.id for row in page]
    goals = await panel_db.active_goal_counts(db, ids)
    last = await panel_db.last_run_at(db, ids)
    items = [
        UserListItem(
            id=row.id,
            email_masked=mask_email(row.email),
            email=row.email if reveal_email else None,
            verified=row.email_verified_at is not None,
            disabled=row.disabled_at is not None,
            created_at=row.created_at,
            active_goals=goals.get(row.id, 0),
            last_run_at=last.get(row.id),
        )
        for row in page
    ]
    next_cursor = encode_cursor(page[-1].created_at, page[-1].id) if len(rows) > limit else None
    return UserSearchResponse(items=items, next_cursor=next_cursor)


async def summary(db: AsyncSession, user_id: UUID, *, reveal_email: bool = False) -> UserSummary:
    user = await panel_db.get_user(db, user_id)
    if user is None:
        raise _NOT_FOUND
    profile = await panel_db.get_profile(db, user_id)
    goals = await panel_db.list_goals(db, user_id)
    success = await panel_db.latest_success(db, user_id)
    failure = await panel_db.latest_failure(db, user_id)
    sign_in = [
        name for name, on in (("password", user.hashed_password), ("google", user.google_sub)) if on
    ]
    return UserSummary(
        id=user.id,
        email_masked=mask_email(user.email),
        email=user.email if reveal_email else None,
        name_masked=mask_name(profile.first_name, profile.last_name) if profile else None,
        verified=user.email_verified_at is not None,
        disabled=user.disabled_at is not None,
        disabled_at=user.disabled_at,
        created_at=user.created_at,
        sign_in=sign_in,
        active_goals=sum(1 for g in goals if g.status == "active"),
        goal_limit=settings.goals_max_active,
        goals_total=len(goals),
        last_success_at=success.finished_at if success else None,
        last_success_kind=success.kind if success else None,
        latest_failure=FailureRef(
            run_id=failure.id,
            kind=failure.kind,
            error_code=failure.error_code,
            finished_at=failure.finished_at,
        )
        if failure
        else None,
        outreach_paused=await panel_db.active_pause(db, user_id) is not None,
    )


async def reveal(db: AsyncSession, user_id: UUID) -> tuple[str | None, str | None]:
    user = await panel_db.get_user(db, user_id)
    if user is None:
        raise _NOT_FOUND
    profile = await panel_db.get_profile(db, user_id)
    name = " ".join(p for p in (profile.first_name, profile.last_name) if p) if profile else None
    return user.email, name or None


async def _require_user(db: AsyncSession, user_id: UUID) -> None:
    if await panel_db.get_user(db, user_id) is None:
        raise _NOT_FOUND


async def onboarding(db: AsyncSession, user_id: UUID) -> OnboardingStatus:
    await _require_user(db, user_id)
    draft = await panel_db.get_onboarding_draft(db, user_id)
    profile = await panel_db.get_profile(db, user_id)
    if profile is not None:
        state = "complete"
    elif draft is not None:
        state = "draft"
    else:
        state = "none"
    missing = [
        field for field in _REQUIRED_PROFILE if profile is None or not getattr(profile, field)
    ]
    links = {
        name: bool(profile and getattr(profile, f"{name}_url"))
        for name in ("linkedin", "github", "portfolio", "x")
    }
    found = []
    if draft is not None:
        found = sorted(
            {
                str(item.get("source") or item.get("kind") or "unknown")
                for item in draft.found
                if isinstance(item, dict)
            }
        )
    return OnboardingStatus(
        state=state,
        step=draft.step if draft else None,
        journey=draft.journey if draft else None,
        lookup_status=draft.lookup_status if draft else None,
        found_sources=found,
        draft_expires_at=draft.expires_at if draft else None,
        profile_exists=profile is not None,
        resume_parsed=bool(profile and profile.resume_parsed_json),
        career_parsed=bool(profile and profile.career_arc_parsed_json),
        links=links,
        missing_fields=missing,
        lookup_runs=[to_item(run) for run in await panel_db.lookup_runs(db, user_id)],
    )


def _goal_item(goal: Goal, last: PipelineRun | None) -> GoalItem:
    return GoalItem(
        id=goal.id,
        journey=goal.journey,
        title=goal.title,
        status=goal.status,
        priority=goal.priority,
        created_at=goal.created_at,
        updated_at=goal.updated_at,
        last_run=to_item(last) if last else None,
    )


async def goals(db: AsyncSession, user_id: UUID) -> list[GoalItem]:
    await _require_user(db, user_id)
    latest = await panel_db.latest_goal_runs(db, user_id)
    return [
        _goal_item(goal, latest.get(goal.id)) for goal in await panel_db.list_goals(db, user_id)
    ]


async def learning(db: AsyncSession, user_id: UUID, goal_id: UUID | None = None) -> LearningSummary:
    rows, last, synced = await panel_db.ratings_summary(db, user_id, goal_id)
    by_value = {str(row[0]): int(row[1]) for row in rows}
    negative = by_value.get("down", 0)
    unsynced = sum(by_value.values()) if last and (synced is None or synced < last) else 0
    return LearningSummary(
        ratings_total=sum(by_value.values()),
        ratings_by_value=by_value,
        negative_feedback=negative,
        unsynced_ratings=unsynced,
        last_rating_at=last,
        notification_feedback_pending=await panel_db.notification_feedback_pending(db, user_id),
    )


def _trace(
    goal: Goal, counts: dict[str, int], last: PipelineRun | None, readiness_ok: bool | None
) -> list[TraceStep]:
    def step(key: str, label: str, count: int, detail: str | None = None) -> TraceStep:
        return TraceStep(
            key=key, label=label, state="done" if count else "empty", detail=detail or f"{count}"
        )

    failed = last is not None and last.status == "failed"
    run_state = TraceStep(
        key="last_run",
        label="Latest run",
        state="not_started" if last is None else "failed" if failed else "done",
        detail=None
        if last is None
        else f"{last.kind}: {last.status}" + (f" ({last.error_code})" if last.error_code else ""),
        at=last.finished_at or last.created_at if last else None,
    )
    tail = [
        step("people", "People found", counts["people"]),
        step("addresses", "People with an address", counts["with_address"]),
        step("drafts", "Messages drafted", counts["drafts"]),
        step("sent", "Messages sent", counts["sent"]),
        step("replied", "Replies", counts["replied"]),
    ]
    if goal.journey == "founder":
        return [
            step("product", "Founder brief and product", counts["products"]),
            run_state,
            step("prospects", "Customer prospects", counts["prospects"]),
            *tail,
        ]
    if goal.journey == "job_seeker":
        ready = TraceStep(
            key="readiness",
            label="Profile ready to search",
            state="unknown" if readiness_ok is None else "done" if readiness_ok else "missing",
        )
        return [
            ready,
            run_state,
            step("companies", "Matching companies", counts["companies"]),
            step("researched", "Companies researched", counts["researched"]),
            *tail,
        ]
    if goal.journey == "meet_people":
        return [
            run_state,
            step("searches", "People searches saved", counts["meet_runs"]),
            *tail,
            step("meetings", "Meetings", counts["meetings"]),
        ]
    return [run_state, step("companies", "Companies", counts["companies"]), *tail]


async def diagnostics(db: AsyncSession, user_id: UUID, goal_id: UUID) -> GoalDiagnostics:
    goal = await panel_db.get_goal(db, user_id, goal_id)
    if goal is None:
        raise _GOAL_NOT_FOUND
    runs = await panel_db.runs_for_goal(db, user_id, goal_id)
    last_attempt = runs[0] if runs else None
    last_success = next((run for run in runs if run.status == "completed"), None)
    missing: list[str] = []
    readiness_ok: bool | None = None
    readiness = "not_applicable"
    if goal.journey == "job_seeker":
        from app.pipelines.job_seeker.services.readiness import get_readiness

        result = await get_readiness(db, user_id=user_id)
        readiness_ok = result.ready_to_search
        readiness = f"{result.level} ({result.score}/100)"
        missing = [gap.key for gap in result.gaps]
    elif goal.journey == "founder":
        counts_ = await panel_db.goal_table_counts(db, user_id, goal_id)
        readiness = "ready" if counts_["products"] else "missing founder brief"
        if not counts_["products"]:
            missing = ["founder_product"]
    counts = await panel_db.goal_table_counts(db, user_id, goal_id)
    if goal.status != "active":
        missing.append(f"goal is {goal.status}")
    exclusions = [
        ExclusionItem(kind=stage, count=int(count))
        for stage, count in await panel_db.stage_counts(db, Company, user_id, goal_id)
        if stage in {"excluded", "dismissed", "not_a_fit", "skipped", "hidden"}
    ]
    trace = _trace(goal, counts, last_attempt, readiness_ok)
    if goal.journey == "founder":
        updated = await panel_db.founder_product_updated(db, user_id, goal_id)
        trace[0].at = updated
        trace[0].detail = f"{counts['products']} product(s); last change shown as version time"
    return GoalDiagnostics(
        goal=_goal_item(goal, last_attempt),
        intent_keys=sorted((goal.intent or {}).keys()),
        missing_inputs=missing,
        readiness=readiness,
        last_attempt=to_item(last_attempt) if last_attempt else None,
        last_success=to_item(last_success) if last_success else None,
        company_stages=[
            StageCount(stage=s, count=int(c))
            for s, c in await panel_db.stage_counts(db, Company, user_id, goal_id)
        ],
        people_stages=[
            StageCount(stage=s, count=int(c))
            for s, c in await panel_db.stage_counts(db, Person, user_id, goal_id)
        ],
        exclusions=exclusions,
        learning=await learning(db, user_id, goal_id),
        journey_trace=trace,
    )


async def companies(
    db: AsyncSession, user_id: UUID, goal_id: UUID | None, cursor: str | None, limit: int
) -> CompaniesPage:
    await _require_user(db, user_id)
    rows = await panel_db.companies_page(
        db, user_id=user_id, goal_id=goal_id, before=decode_cursor(cursor), limit=limit
    )
    page = rows[:limit]
    researched = await panel_db.researched_company_ids(db, user_id, [row.id for row in page])
    items = [
        CompanyRow(
            id=row.id,
            goal_id=row.goal_id,
            domain=row.domain,
            stage=row.stage,
            fit_score=row.fit_score,
            fit_reasons=list(row.fit_reasons or [])[:8],
            is_hiring=row.is_hiring,
            open_roles=row.open_roles,
            matched_role_title=row.matched_role_title,
            match_source=row.match_source,
            verified_via=row.verified_via,
            researched=row.id in researched,
            contacted_at=row.contacted_at,
            created_at=row.created_at,
            updated_at=row.updated_at,
        )
        for row in page
    ]
    next_cursor = encode_cursor(page[-1].updated_at, page[-1].id) if len(rows) > limit else None
    return CompaniesPage(items=items, next_cursor=next_cursor)


def _email_state(person: Person) -> str | None:
    if person.email is None:
        return "none"
    return person.email_status or "unknown"


async def people(
    db: AsyncSession, user_id: UUID, goal_id: UUID | None, cursor: str | None, limit: int
) -> PeoplePage:
    await _require_user(db, user_id)
    rows = await panel_db.people_page(
        db, user_id=user_id, goal_id=goal_id, before=decode_cursor(cursor), limit=limit
    )
    page = rows[:limit]
    items = [
        PersonRow(
            id=person.id,
            goal_id=person.goal_id,
            company_domain=domain or person.org_domain,
            role_category=person.role_category,
            title=person.title,
            source=person.source,
            source_seen_at=person.last_seen_at or person.first_found_at,
            email_state=_email_state(person),
            email_confidence=person.email_confidence,
            email_provider=person.email_provider,
            stage=person.stage,
            outcome=person.outcome,
            contacted_at=person.contacted_at,
            replied_at=person.replied_at,
        )
        for person, domain in page
    ]
    last = page[-1][0] if page else None
    next_cursor = encode_cursor(last.updated_at, last.id) if last and len(rows) > limit else None
    return PeoplePage(items=items, next_cursor=next_cursor)


async def today(db: AsyncSession, user_id: UUID) -> TodayState:
    await _require_user(db, user_id)
    pending, snoozed, done = await panel_db.today_counts(db, user_id)
    s = await panel_db.get_settings(db, user_id)
    return TodayState(
        pending=int(pending or 0),
        snoozed=int(snoozed or 0),
        done=int(done or 0),
        review_waiting=await panel_db.review_waiting(db, user_id),
        routine_enabled=bool(s and s.routine_enabled),
        routine_hour=s.routine_hour if s else 21,
        routine_daily_limit=s.routine_daily_limit if s else 0,
        routine_last_run_at=s.routine_last_run_at if s else None,
        timezone=s.timezone if s else "UTC",
        daily_review_enabled=bool(s and s.daily_review_enabled),
        opportunity_alerts_enabled=bool(s and s.opportunity_alerts_enabled),
    )


def message_state(draft: OutreachDraft) -> str:
    if draft.sent_at is not None:
        return "sent"
    if draft.send_claimed_at is not None:
        return "sending"
    if draft.send_error:
        return "stopped" if draft.send_error in {REPLIED, BOUNCED} else "failed"
    if draft.scheduled_for is not None:
        return "scheduled"
    return "draft"


async def messages(
    db: AsyncSession, user_id: UUID, goal_id: UUID | None, cursor: str | None, limit: int
) -> MessagesPage:
    await _require_user(db, user_id)
    rows = await panel_db.drafts_page(
        db, user_id=user_id, goal_id=goal_id, before=decode_cursor(cursor), limit=limit
    )
    page = rows[:limit]
    items = [
        MessageRow(
            draft_id=draft.id,
            goal_id=draft.goal_id,
            person_id=draft.person_id,
            channel=draft.channel,
            sequence_index=draft.sequence_index,
            state=message_state(draft),  # type: ignore[arg-type]
            scheduled_for=draft.scheduled_for,
            sent_at=draft.sent_at,
            send_error=(draft.send_error or None) and draft.send_error[:200],
            replied_at=replied_at,
            created_at=draft.created_at,
        )
        for draft, replied_at in page
    ]
    last = page[-1][0] if page else None
    next_cursor = encode_cursor(last.updated_at, last.id) if last and len(rows) > limit else None
    return MessagesPage(items=items, next_cursor=next_cursor)


async def connections(db: AsyncSession, user_id: UUID) -> ConnectionsResponse:
    await _require_user(db, user_id)
    rows = await panel_db.connections(db, user_id)
    user_keys = {
        row.provider for row in rows if row.encrypted_api_key and row.status == "connected"
    }
    gmail = next((row for row in rows if row.provider == "gmail"), None)
    from datetime import UTC, datetime

    if gmail is None:
        gmail_state = "none"
    elif gmail.status != "connected":
        gmail_state = "error" if gmail.status == "error" else "disconnected"
    elif (
        gmail.token_expires_at
        and gmail.token_expires_at < datetime.now(UTC)
        and not gmail.encrypted_refresh_token
    ):
        gmail_state = "expired"
    else:
        gmail_state = "connected"
    user = await panel_db.get_user(db, user_id)
    s = await panel_db.get_settings(db, user_id)
    return ConnectionsResponse(
        connections=[
            ConnectionRow(
                provider=row.provider,
                status=row.status,
                kind="api_key" if row.encrypted_api_key else "oauth",
                token_expires_at=row.token_expires_at,
                last_validated_at=row.last_validated_at,
                updated_at=row.updated_at,
            )
            for row in rows
        ],
        gmail=gmail_state,  # type: ignore[arg-type]
        gmail_mailbox_masked=mask_email(user.email) if gmail and user else None,
        assignments=[
            AssignmentRow(
                purpose=row.purpose,
                provider=row.provider,
                model=row.model,
                key_source="user" if row.provider in user_keys else "platform",
            )
            for row in await panel_db.assignments(db, user_id)
        ],
        sending_mode=s.sending_mode if s else "manual",
        auto_follow_ups=bool(s and s.auto_follow_ups),
        follow_up_cadence=s.follow_up_cadence if s else "standard",
    )


async def notifications(
    db: AsyncSession, user_id: UUID, cursor: str | None, limit: int
) -> NotificationsResponse:
    await _require_user(db, user_id)
    rows = await panel_db.notifications_page(
        db, user_id=user_id, before=decode_cursor(cursor), limit=limit
    )
    page = rows[:limit]
    s = await panel_db.get_settings(db, user_id)
    return NotificationsResponse(
        alerts_enabled=bool(s and s.opportunity_alerts_enabled),
        items=[
            NotificationRow(
                id=row.id,
                goal_id=row.goal_id,
                kind=row.kind,
                signal_type=row.signal_type,
                provider=row.provider,
                domain=row.domain,
                created_at=row.created_at,
                seen_at=row.seen_at,
                opened_at=row.opened_at,
                researched_at=row.researched_at,
                dismissed_at=row.dismissed_at,
            )
            for row in page
        ],
        next_cursor=encode_cursor(page[-1].created_at, page[-1].id) if len(rows) > limit else None,
    )
