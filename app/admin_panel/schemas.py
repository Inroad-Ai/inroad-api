"""Response and request models for the admin panel. Nothing here carries a
message body, resume text, key, token or mailbox content."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.core.admin_audit import AdminReason

# ---------- shared ----------


class Window(BaseModel):
    days: int
    start: datetime
    end: datetime


class PeerState(BaseModel):
    """How a peer service answered: data is shown with its time, never as zero."""

    service: str
    state: Literal["ok", "unavailable", "not_configured", "forbidden"]
    checked_at: datetime
    detail: str | None = None


class SensitiveRequest(BaseModel):
    reason: AdminReason
    case_reference: str = Field(min_length=3, max_length=80)
    note: str | None = Field(default=None, max_length=500)


# ---------- overview ----------


class CountItem(BaseModel):
    key: str
    label: str
    value: int | None
    href: str | None = None


class JourneyGoals(BaseModel):
    journey: str
    active: int
    paused: int
    done: int


class DayPoint(BaseModel):
    day: date
    signups: int
    runs_completed: int
    runs_failed: int
    sent: int


class FunnelStep(BaseModel):
    key: str
    label: str
    value: int


class Metric(BaseModel):
    key: str
    label: str
    value: float | None
    numerator: int | None = None
    denominator: int | None = None
    unit: Literal["percent", "seconds", "count", "usd"] = "percent"
    definition: str
    note: str | None = None


class OverviewResponse(BaseModel):
    window: Window
    journey: str | None
    generated_at: datetime
    totals: list[CountItem]
    goals_by_journey: list[JourneyGoals]
    timeseries: list[DayPoint]
    funnel: list[FunnelStep]
    metrics: list[Metric]


# ---------- users ----------


class UserListItem(BaseModel):
    id: UUID
    email_masked: str | None
    email: str | None = None
    verified: bool
    disabled: bool
    created_at: datetime
    active_goals: int
    last_run_at: datetime | None


class UserSearchResponse(BaseModel):
    items: list[UserListItem]
    next_cursor: str | None


class FailureRef(BaseModel):
    run_id: UUID
    kind: str
    error_code: str | None
    finished_at: datetime | None


class UserSummary(BaseModel):
    id: UUID
    email_masked: str | None
    email: str | None = None
    name_masked: str | None
    verified: bool
    disabled: bool
    disabled_at: datetime | None
    created_at: datetime
    sign_in: list[str]
    active_goals: int
    goal_limit: int
    goals_total: int
    last_success_at: datetime | None
    last_success_kind: str | None
    latest_failure: FailureRef | None
    outreach_paused: bool


class RevealResponse(BaseModel):
    email: str | None
    name: str | None


class OnboardingStatus(BaseModel):
    state: Literal["none", "draft", "complete"]
    step: int | None
    journey: str | None
    lookup_status: str | None
    found_sources: list[str]
    draft_expires_at: datetime | None
    profile_exists: bool
    resume_parsed: bool
    career_parsed: bool
    links: dict[str, bool]
    missing_fields: list[str]
    lookup_runs: list[RunListItem]


class GoalItem(BaseModel):
    id: UUID
    journey: str
    title: str
    status: str
    priority: int
    created_at: datetime
    updated_at: datetime
    last_run: RunListItem | None


class StageCount(BaseModel):
    stage: str
    count: int


class ExclusionItem(BaseModel):
    kind: str
    count: int


class GoalDiagnostics(BaseModel):
    goal: GoalItem
    intent_keys: list[str]
    missing_inputs: list[str]
    readiness: str
    last_attempt: RunListItem | None
    last_success: RunListItem | None
    company_stages: list[StageCount]
    people_stages: list[StageCount]
    exclusions: list[ExclusionItem]
    learning: LearningSummary
    journey_trace: list[TraceStep]


class TraceStep(BaseModel):
    key: str
    label: str
    state: Literal["done", "missing", "failed", "empty", "not_started", "unknown"]
    detail: str | None = None
    at: datetime | None = None


class CompanyRow(BaseModel):
    id: UUID
    goal_id: UUID
    domain: str
    stage: str
    fit_score: int | None
    fit_reasons: list[str]
    is_hiring: bool | None
    open_roles: int | None
    matched_role_title: str | None
    match_source: str | None
    verified_via: str | None
    researched: bool
    contacted_at: datetime | None
    created_at: datetime
    updated_at: datetime


class PersonRow(BaseModel):
    id: UUID
    goal_id: UUID
    company_domain: str | None
    role_category: str
    title: str | None
    source: str | None
    source_seen_at: datetime | None
    email_state: str | None
    email_confidence: int | None
    email_provider: str | None
    stage: str
    outcome: str | None
    contacted_at: datetime | None
    replied_at: datetime | None


class CompaniesPage(BaseModel):
    items: list[CompanyRow]
    next_cursor: str | None = None


class PeoplePage(BaseModel):
    items: list[PersonRow]
    next_cursor: str | None = None


class MessagesPage(BaseModel):
    items: list[MessageRow]
    next_cursor: str | None = None


class RunsPage(BaseModel):
    items: list[RunListItem]
    next_cursor: str | None = None


class TodayState(BaseModel):
    pending: int
    snoozed: int
    done: int
    review_waiting: int
    routine_enabled: bool
    routine_hour: int
    routine_daily_limit: int
    routine_last_run_at: datetime | None
    timezone: str
    daily_review_enabled: bool
    opportunity_alerts_enabled: bool


class MessageRow(BaseModel):
    draft_id: UUID
    goal_id: UUID
    person_id: UUID
    channel: str
    sequence_index: int
    state: Literal["draft", "scheduled", "sending", "sent", "failed", "stopped"]
    scheduled_for: datetime | None
    sent_at: datetime | None
    send_error: str | None
    replied_at: datetime | None
    created_at: datetime


class ConnectionRow(BaseModel):
    provider: str
    status: str
    kind: Literal["api_key", "oauth"]
    token_expires_at: datetime | None
    last_validated_at: datetime | None
    updated_at: datetime


class AssignmentRow(BaseModel):
    purpose: str
    provider: str
    model: str
    key_source: Literal["user", "platform"]


class ConnectionsResponse(BaseModel):
    connections: list[ConnectionRow]
    gmail: Literal["connected", "expired", "disconnected", "error", "none"]
    gmail_mailbox_masked: str | None
    assignments: list[AssignmentRow]
    sending_mode: str
    auto_follow_ups: bool
    follow_up_cadence: str


class LearningSummary(BaseModel):
    ratings_total: int
    ratings_by_value: dict[str, int]
    negative_feedback: int
    unsynced_ratings: int
    last_rating_at: datetime | None
    notification_feedback_pending: int


class NotificationRow(BaseModel):
    id: UUID
    goal_id: UUID
    kind: str
    signal_type: str
    provider: str
    domain: str
    created_at: datetime
    seen_at: datetime | None
    opened_at: datetime | None
    researched_at: datetime | None
    dismissed_at: datetime | None


class NotificationsResponse(BaseModel):
    alerts_enabled: bool
    items: list[NotificationRow]
    next_cursor: str | None


# ---------- runs ----------


class RunListItem(BaseModel):
    id: UUID
    user_id: UUID
    goal_id: UUID | None
    kind: str
    status: str
    outcome: Literal["running", "waiting", "succeeded", "no_results", "failed"]
    subject: str
    error_code: str | None
    handed_off_to: str | None
    created_at: datetime
    enqueued_at: datetime | None
    started_at: datetime | None
    finished_at: datetime | None
    duration_ms: int | None


class RunStep(BaseModel):
    id: UUID
    name: str
    status: str
    error: str | None
    started_at: datetime
    finished_at: datetime | None
    duration_ms: int | None
    output_keys: list[str]
    output_counts: dict[str, int]


class RelatedRun(BaseModel):
    id: UUID
    kind: str
    status: str
    relation: Literal["same_goal_before", "same_goal_after", "handed_off"]
    created_at: datetime


class _AlwaysSent(BaseModel):
    """A field with a default is still in every answer, so the contract says required."""

    model_config = ConfigDict(json_schema_serialization_defaults_required=True)


class RunFact(_AlwaysSent):
    label: str
    values: list[str]


class RunResultSource(_AlwaysSent):
    """Where one result was read, with the exact words when they were kept."""

    url: str
    quote: str | None = None
    date: str | None = None


class RunResultItem(_AlwaysSent):
    title: str
    url: str | None = None
    summary: str | None = None
    reason: str | None = None
    score: int | None = None
    facts: list[RunFact] = Field(default_factory=list)
    found_by: list[str] = Field(default_factory=list)
    sources: list[RunResultSource] = Field(default_factory=list)


class RunResultGroup(_AlwaysSent):
    key: str
    label: str
    # How many there are; `items` holds the first of them.
    total: int
    items: list[RunResultItem]


class RunOutput(_AlwaysSent):
    """What a run gave back. No groups: nothing was saved."""

    groups: list[RunResultGroup] = Field(default_factory=list)
    totals: list[RunFact] = Field(default_factory=list)
    removed: list[RunFact] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


class RunDetail(BaseModel):
    run: RunListItem
    input: list[RunFact]
    input_note: str | None
    output: RunOutput
    journey: str | None
    error: str | None
    params_keys: list[str]
    steps: list[RunStep]
    related: list[RelatedRun]
    agent_job_id: str | None
    retryable: bool
    retry_blocked_reason: str | None


class EvidenceRef(BaseModel):
    kind: str
    label: str
    url: str | None
    fetched_at: datetime | None
    check: str | None


class RunEvidence(BaseModel):
    run_id: UUID
    sources: list[EvidenceRef]
    checks: list[EvidenceRef]
    related_jobs: list[JobRunRow]


class FailureGroup(BaseModel):
    kind: str
    error_code: str | None
    count: int
    users: int
    first_seen: datetime
    last_seen: datetime
    sample_run_ids: list[UUID]


class FailureGroups(BaseModel):
    window: Window
    groups: list[FailureGroup]
    job_failures: list[JobFailureGroup]


class JobFailureGroup(BaseModel):
    function: str
    count: int
    last_seen: datetime
    last_error: str | None


class JobRunRow(BaseModel):
    id: UUID
    service: str
    function: str
    job_id: str
    job_try: int
    is_cron: bool
    status: str
    enqueued_at: datetime | None
    started_at: datetime
    finished_at: datetime | None
    duration_ms: int | None
    error: str | None
    summary: dict[str, Any] | None


class JobSummary(BaseModel):
    service: str
    function: str
    is_cron: bool
    runs: int
    failed: int
    last_started_at: datetime | None
    last_status: str | None
    last_success_at: datetime | None
    last_error: str | None


class JobsResponse(BaseModel):
    window: Window
    jobs: list[JobSummary]
    recent: list[JobRunRow]
    peers: list[PeerState]


class RetryRequest(SensitiveRequest):
    expected_status: Literal["failed"]
    idempotency_key: str = Field(min_length=8, max_length=80)


class OperationResponse(BaseModel):
    id: UUID
    kind: str
    status: Literal["queued", "running", "succeeded", "failed"]
    target_type: str
    target_id: str
    progress: dict[str, Any]
    result: dict[str, Any] | None
    safe_error: str | None
    audit_event_id: UUID | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


# ---------- outreach ----------


class DecisionEvent(BaseModel):
    at: datetime | None
    step: Literal[
        "drafted",
        "suppression_check",
        "address_check",
        "approval",
        "scheduled",
        "dispatch",
        "provider",
        "reply",
        "stop",
        "log",
    ]
    decision: str
    reason: str | None
    sequence_index: int | None = None
    source: str


class OutreachDecisions(BaseModel):
    draft_id: UUID
    goal_id: UUID
    person_id: UUID
    channel: str
    sequence_index: int
    address_class: str | None
    address_confidence: int | None
    suppressed: bool
    suppression_reason: str | None
    sending_mode: str
    delivery: Literal[
        "draft", "scheduled", "sending", "delivery_unknown", "accepted", "failed", "stopped"
    ]
    next_step: str
    events: list[DecisionEvent]


class OutreachPauseRequest(SensitiveRequest):
    user_id: UUID | None = None
    hours: int = Field(ge=1, le=168)


class OutreachPauseRow(BaseModel):
    id: UUID
    user_id: UUID | None
    scope: Literal["all", "user"]
    reason: str
    case_reference: str | None
    created_by: UUID
    created_at: datetime
    expires_at: datetime
    lifted_at: datetime | None
    active: bool


class OutreachOverview(BaseModel):
    window: Window
    drafts: int
    scheduled: int
    sent: int
    failed: int
    delivery_unknown: int
    replies: int
    bounced: int
    log_actions: list[CountItem]
    pauses: list[OutreachPauseRow]


# ---------- companies, sources, health ----------


class CompanyDirectoryItem(BaseModel):
    domain: str
    names: list[str]
    sources: list[str]
    country: str | None
    hiring: bool | None
    affected_goals: int
    affected_users: int


class CompanyDirectory(BaseModel):
    items: list[CompanyDirectoryItem]
    next_cursor: str | None
    peer: PeerState


class StageShare(BaseModel):
    stage: str
    goals: int


class CompanyDetail(BaseModel):
    domain: str
    shared: dict[str, Any] | None
    peer: PeerState
    affected_goals: int
    affected_users: int
    stages: list[StageShare]
    research_runs_here: int
    last_researched_at: datetime | None


class SourcesResponse(BaseModel):
    sourcing: dict[str, Any] | None
    intelligence: dict[str, Any] | None
    peers: list[PeerState]


class QueueState(BaseModel):
    service: str
    queue: str
    waiting: int | None
    oldest_waiting_seconds: float | None
    in_progress: int | None
    worker_heartbeat: bool | None


class ServiceHealth(BaseModel):
    service: str
    state: Literal["ok", "degraded", "unavailable", "not_configured"]
    checked_at: datetime
    latency_ms: int | None
    dependencies: dict[str, bool]
    detail: str | None


class HealthResponse(BaseModel):
    checked_at: datetime
    services: list[ServiceHealth]
    queues: list[QueueState]
    runs_waiting: int
    oldest_waiting_run_seconds: float | None
    last_good: list[CountItemAt]
    incidents: list[Incident]


class CountItemAt(BaseModel):
    key: str
    label: str
    at: datetime | None


class Incident(BaseModel):
    service: str
    impact: str
    first_observed: datetime | None
    last_good: datetime | None
    responder: str | None


class FeedRebuildResponse(BaseModel):
    state: Literal["queued", "already_running", "unavailable"]
    operation_id: UUID | None


# ---------- AI usage ----------


class UsageRow(BaseModel):
    provider: str
    model: str
    purpose: str
    key_source: str
    calls: int
    failed: int
    input_tokens: int
    output_tokens: int
    p50_latency_ms: int | None
    cost_usd: float | None
    priced: bool


class AiUsageResponse(BaseModel):
    window: Window
    pricing_version: str
    assignments: list[CountItem]
    user_key_accounts: int
    platform_key_accounts: int
    agent_usage: list[UsageRow]
    total_cost_usd: float | None
    unpriced_calls: int
    platform_share: float | None
    peer: PeerState


# ---------- audit, staff, lifecycle ----------


class AuditRow(BaseModel):
    id: UUID
    created_at: datetime
    admin_user_id: UUID | None
    admin_email: str | None
    action: str
    outcome: str
    target_user_id: UUID | None
    target_type: str | None
    target_id: str | None
    reason: str | None
    case_reference: str | None
    request_id: str | None
    details: dict[str, Any]


class AuditPage(BaseModel):
    items: list[AuditRow]
    next_cursor: str | None
    scope: Literal["own", "all"]


class StaffRow(BaseModel):
    id: UUID
    email: str
    name: str
    role: str
    status: str
    last_login_at: datetime | None
    created_at: datetime
    active_sessions: int


class StaffInvite(SensitiveRequest):
    email: str = Field(min_length=3, max_length=254, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    name: str = Field(min_length=1, max_length=120)
    role: Literal["viewer", "support", "operator", "owner"]


class StaffUpdate(SensitiveRequest):
    role: Literal["viewer", "support", "operator", "owner"] | None = None
    status: Literal["active", "disabled"] | None = None


class ActionResult(BaseModel):
    ok: bool
    audit_event_id: UUID
    detail: str


class ExportCreated(BaseModel):
    download_token: str
    expires_at: datetime
    audit_event_id: UUID


for _model in [m for m in list(globals().values()) if isinstance(m, type)]:
    if issubclass(_model, BaseModel) and _model is not BaseModel and _model.__module__ == __name__:
        _model.model_rebuild()


# ---------- Explore (published copies only) ----------


class ExploreIndustryRow(BaseModel):
    slug: str
    name: str
    version: int
    companies: int
    published_at: datetime
    copied_at: datetime


class ExploreRequestRow(BaseModel):
    slug: str
    people: int
    last_asked_at: datetime


class ExploreResponse(BaseModel):
    items: list[ExploreIndustryRow]
    next_cursor: str | None
    requested: list[ExploreRequestRow]
