"""The sole source of truth for administrator roles and permissions."""

from __future__ import annotations

from enum import IntEnum, StrEnum


class AdminRole(IntEnum):
    VIEWER = 0
    SUPPORT = 1
    OPERATOR = 2
    OWNER = 3


class AdminPermission(StrEnum):
    ADMIN_ME_READ = "admin.me.read"
    AUDIT_READ_OWN = "audit.read_own"
    STATS_READ = "stats.read"
    HEALTH_READ = "health.read"
    USERS_READ = "users.read"
    COMPANIES_READ = "companies.read"
    RUNS_READ = "runs.read"
    SOURCING_READ = "sourcing.read"
    INTEL_READ = "intel.read"
    USERS_REVEAL_PII = "users.reveal_pii"
    USERS_FORCE_LOGOUT = "users.force_logout"
    USERS_MARK_VERIFIED = "users.mark_verified"
    USERS_DISABLE = "users.disable"
    USERS_ENABLE = "users.enable"
    USERS_EXPORT = "users.export"
    USERS_DELETE = "users.delete"
    RUNS_RETRY = "runs.retry"
    RUNS_CANCEL = "runs.cancel"
    COMPANIES_RERUN_RESEARCH = "companies.rerun_research"
    INTEL_REBUILD_FEED = "intel.rebuild_feed"
    SOURCING_PAUSE_SOURCE = "sourcing.pause_source"
    SOURCING_RESUME_SOURCE = "sourcing.resume_source"
    SOURCING_TRIGGER_SCAN = "sourcing.trigger_scan"
    ADMINS_MANAGE = "admins.manage"
    AUDIT_READ_ALL = "audit.read_all"


MIN_ROLE: dict[AdminPermission, AdminRole] = {
    AdminPermission.ADMIN_ME_READ: AdminRole.VIEWER,
    AdminPermission.AUDIT_READ_OWN: AdminRole.VIEWER,
    AdminPermission.STATS_READ: AdminRole.VIEWER,
    AdminPermission.HEALTH_READ: AdminRole.VIEWER,
    AdminPermission.USERS_READ: AdminRole.VIEWER,
    AdminPermission.COMPANIES_READ: AdminRole.VIEWER,
    AdminPermission.RUNS_READ: AdminRole.VIEWER,
    AdminPermission.SOURCING_READ: AdminRole.VIEWER,
    AdminPermission.INTEL_READ: AdminRole.VIEWER,
    AdminPermission.USERS_REVEAL_PII: AdminRole.SUPPORT,
    AdminPermission.USERS_FORCE_LOGOUT: AdminRole.SUPPORT,
    AdminPermission.USERS_MARK_VERIFIED: AdminRole.SUPPORT,
    AdminPermission.USERS_DISABLE: AdminRole.OPERATOR,
    AdminPermission.USERS_ENABLE: AdminRole.OPERATOR,
    AdminPermission.USERS_EXPORT: AdminRole.OPERATOR,
    AdminPermission.USERS_DELETE: AdminRole.OWNER,
    AdminPermission.RUNS_RETRY: AdminRole.OPERATOR,
    AdminPermission.RUNS_CANCEL: AdminRole.OPERATOR,
    AdminPermission.COMPANIES_RERUN_RESEARCH: AdminRole.OPERATOR,
    AdminPermission.INTEL_REBUILD_FEED: AdminRole.OPERATOR,
    AdminPermission.SOURCING_PAUSE_SOURCE: AdminRole.OPERATOR,
    AdminPermission.SOURCING_RESUME_SOURCE: AdminRole.OPERATOR,
    AdminPermission.SOURCING_TRIGGER_SCAN: AdminRole.OPERATOR,
    AdminPermission.ADMINS_MANAGE: AdminRole.OWNER,
    AdminPermission.AUDIT_READ_ALL: AdminRole.OWNER,
}


def permissions_for(role: str) -> list[AdminPermission]:
    """Return permissions for a persisted role, refusing unknown values."""
    try:
        current = AdminRole[role.upper()]
    except KeyError as exc:
        raise ValueError(f"unknown administrator role: {role}") from exc
    return [permission for permission, minimum in MIN_ROLE.items() if current >= minimum]


def has_permission(role: str, permission: AdminPermission) -> bool:
    return permission in permissions_for(role)
