"""Closed vocabulary for the administrator audit trail."""

from __future__ import annotations

from enum import StrEnum


class AdminAuditAction(StrEnum):
    LOGIN_REFUSED = "admin.login_refused"
    LOGIN_CODE_ISSUED = "admin.login_code_issued"
    LOGIN_SUCCEEDED = "admin.login_succeeded"
    LOGOUT = "admin.logout"
    USERS_VIEW = "users.view"
    USERS_REVEAL_PII = "users.reveal_pii"
    USERS_SEARCH = "users.search"
    OUTREACH_VIEW = "outreach.view"
    OUTREACH_PAUSE = "outreach.pause"
    OUTREACH_RESUME = "outreach.resume"
    HEALTH_VIEW = "health.view"
    HEALTH_RESPONDER = "health.responder"
    STATS_VIEW = "stats.view"
    AI_USAGE_VIEW = "ai_usage.view"
    USERS_EXPORT_REDEEM = "users.export_redeem"
    ADMINS_REVOKE = "admins.revoke"
    PERMISSION_DENIED = "admin.permission_denied"
    COMPANIES_VIEW = "companies.view"
    RUNS_VIEW = "runs.view"
    FAILURES_VIEW = "failures.view"
    SOURCING_VIEW = "sourcing.view"
    INTEL_VIEW = "intel.view"
    AUDIT_VIEW = "audit.view"
    USERS_FORCE_LOGOUT = "users.force_logout"
    USERS_MARK_VERIFIED = "users.mark_verified"
    USERS_DISABLE = "users.disable"
    USERS_ENABLE = "users.enable"
    USERS_EXPORT = "users.export"
    USERS_DELETE = "users.delete"
    ADMINS_INVITE = "admins.invite"
    ADMINS_UPDATE = "admins.update"
    RUNS_RETRY = "runs.retry"
    RUNS_CANCEL = "runs.cancel"
    COMPANIES_RERUN_RESEARCH = "companies.rerun_research"
    INTEL_REBUILD_FEED = "intel.rebuild_feed"
    SOURCING_PAUSE_SOURCE = "sourcing.pause_source"
    SOURCING_RESUME_SOURCE = "sourcing.resume_source"
    SOURCING_TRIGGER_SCAN = "sourcing.trigger_scan"
    EVALS_RUN = "evals.run"


class AdminAuditOutcome(StrEnum):
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    REFUSED = "refused"


class AdminReason(StrEnum):
    SUPPORT_REQUEST = "support_request"
    BUG_INVESTIGATION = "bug_investigation"
    ABUSE_OR_FRAUD = "abuse_or_fraud"
    DATA_REQUEST = "data_request"
    OPERATIONS = "operations"
    SECURITY_INCIDENT = "security_incident"
