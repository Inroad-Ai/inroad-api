"""Closed vocabulary for the Phase 0 administrator audit trail."""

from __future__ import annotations

from enum import StrEnum


class AdminAuditAction(StrEnum):
    LOGIN_REFUSED = "admin.login_refused"
    LOGIN_CODE_ISSUED = "admin.login_code_issued"
    LOGIN_SUCCEEDED = "admin.login_succeeded"
    LOGOUT = "admin.logout"
    USERS_VIEW = "users.view"
    USERS_REVEAL_PII = "users.reveal_pii"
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
