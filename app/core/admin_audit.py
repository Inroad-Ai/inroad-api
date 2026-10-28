"""Closed vocabulary for the Phase 0 administrator audit trail."""

from __future__ import annotations

from enum import StrEnum


class AdminAuditAction(StrEnum):
    LOGIN_REFUSED = "admin.login_refused"
    LOGIN_CODE_ISSUED = "admin.login_code_issued"
    LOGIN_SUCCEEDED = "admin.login_succeeded"
    LOGOUT = "admin.logout"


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
