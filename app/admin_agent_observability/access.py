"""Who may open agent observability. These pages show full model input and
output, so plain viewers are refused even though they hold runs.read."""

from __future__ import annotations

from fastapi import Depends

from app.core.admin_auth import AdminActor, require_admin_permission
from app.core.admin_permissions import AdminPermission, AdminRole
from app.core.errors import AppError

_runs_read = require_admin_permission(AdminPermission.RUNS_READ)
_evals_run = require_admin_permission(AdminPermission.EVALS_RUN)


def has_access(role: str) -> bool:
    try:
        return AdminRole[role.upper()] >= AdminRole.SUPPORT
    except KeyError:
        return False


async def require_agent_runs_access(actor: AdminActor = Depends(_runs_read)) -> AdminActor:
    if not has_access(actor.user.role):
        raise AppError("admin_permission_denied", "You do not have access to this", status_code=403)
    return actor


async def require_evals_run_access(
    actor: AdminActor = Depends(_evals_run),
    _reader: AdminActor = Depends(require_agent_runs_access),
) -> AdminActor:
    """Starting an evaluation costs money, and its results are agent runs to read."""
    return actor


# Read by the route-policy test, which checks every admin route names a
# central permission. Authorization itself happens above at request time.
require_agent_runs_access.admin_permission = AdminPermission.RUNS_READ  # type: ignore[attr-defined]
require_evals_run_access.admin_permission = AdminPermission.EVALS_RUN  # type: ignore[attr-defined]
