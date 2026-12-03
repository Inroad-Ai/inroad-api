from __future__ import annotations

import re
from datetime import datetime
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError

from app.core.settings import settings
from app.schemas.admin.runs import (
    AdminCoverageItem,
    AdminProviderUsage,
    AdminResearchDiagnostics,
    AdminResearchSource,
    AdminServiceError,
    AdminSourcingRun,
    AdminStageTiming,
)
from app.services.admin.service_client import AdminPeerClient, AdminPeerError

_Model = TypeVar("_Model", bound=BaseModel)
_MAX_TEXT = 500
_ERROR_TYPE = re.compile(r"\(([A-Za-z0-9_:.\-]+)\)\s*$")

# Which sourcing component produced each dossier category, and stage_ms key.
_COMPONENTS = {
    "people": "people collector (/v1/company-people)",
    "news": "signals collector (/v1/company-signals)",
    "signals": "signals collector (/v1/company-signals)",
}
_DEFAULT_COMPONENT = "company research (/v1/company-research)"
_STAGE_ORDER = {"research": 0, "people": 1, "signals": 2}

# Mirrors the exception classes the sourcing client raises.
_EXPLANATIONS = {
    "SourcingAuthError": (
        "inroad-sourcing refused inroad-api's service token (HTTP 401 or 403). "
        "inroad-api is missing from this collector's caller allow-list in sourcing "
        "(PEOPLE_COLLECT_CALLERS, SIGNAL_COLLECT_CALLERS and their _READ_ pairs), "
        "or its public key is not in SERVICE_AUTH_TRUSTED_ISSUERS."
    ),
    "SourcingUnavailable": (
        "inroad-sourcing did not answer, or kept answering 429 or 5xx after retries."
    ),
    "SourcingWaitTimeout": "The sourcing run did not finish before inroad-api stopped waiting.",
    "SourcingNotConfigured": "inroad-api has no sourcing URL or service key configured.",
    "SourcingRequestRejected": "inroad-sourcing rejected the request as invalid (HTTP 4xx).",
    "SourcingProtocolError": "inroad-sourcing answered with a response inroad-api could not read.",
    "SourcingRunNotFound": "inroad-sourcing has no record of this run (HTTP 404).",
    "SourcingConflict": "inroad-sourcing reported a conflicting run (HTTP 409).",
}

# Sourcing settings that gate each category's routes for the inroad-api caller.
_CALLER_SETTINGS = {
    "people": ["PEOPLE_COLLECT_CALLERS", "PEOPLE_READ_CALLERS"],
    "news": ["SIGNAL_COLLECT_CALLERS", "SIGNAL_READ_CALLERS"],
    "signals": ["SIGNAL_COLLECT_CALLERS", "SIGNAL_READ_CALLERS"],
}
_DEFAULT_CALLER_SETTINGS = ["RESEARCH_COLLECT_CALLERS", "RESEARCH_READ_CALLERS"]


def _fix(category: str, error_type: str | None) -> tuple[str | None, list[str]]:
    if error_type == "SourcingAuthError":
        return (
            "Add inroad-api to these settings in inroad-sourcing's environment, then restart it.",
            _CALLER_SETTINGS.get(category, _DEFAULT_CALLER_SETTINGS),
        )
    if error_type == "SourcingNotConfigured":
        return (
            "Set the sourcing URL and service key in inroad-api's environment.",
            ["INROAD_SOURCING_BASE_URL", "INROAD_SERVICE_TOKEN_PRIVATE_KEY"],
        )
    return None, []


def from_raw_response(raw: Any) -> AdminResearchDiagnostics:
    """Read the stored dossier field by field, so a malformed or older shape
    degrades to missing sections instead of failing the page."""
    data = raw if isinstance(raw, dict) else {}
    return AdminResearchDiagnostics(
        domain=_text(data.get("domain")),
        research_backend=_text(data.get("research_backend")),
        researched_at=_when(data.get("researched_at")),
        research_reused=data.get("research_reused")
        if isinstance(data.get("research_reused"), bool)
        else None,
        sourcing_run_id=_text(data.get("sourcing_run_id")),
        errors=_errors(data.get("errors")),
        partial_failures=[
            text for item in _list(data.get("partial_failures")) if (text := _text(item))
        ],
        not_collected={
            str(key): text
            for key, value in _dict(data.get("not_collected")).items()
            if (text := _text(value))
        },
        coverage=_coverage(data.get("coverage")),
        stage_timings=sorted(
            (
                AdminStageTiming(
                    stage=str(stage), service="inroad-sourcing", duration_ms=int(value)
                )
                for stage, value in _dict(data.get("stage_ms")).items()
                if isinstance(value, int | float)
            ),
            key=lambda timing: _STAGE_ORDER.get(timing.stage, len(_STAGE_ORDER)),
        ),
        provider_usage=_models(AdminProviderUsage, data.get("provider_usage")),
        sources=_models(AdminResearchSource, data.get("sources")),
    )


async def attach_sourcing_run(diagnostics: AdminResearchDiagnostics) -> None:
    """Best effort: the stored dossier is still useful when sourcing is down."""
    run_id = diagnostics.sourcing_run_id
    if not run_id:
        return
    try:
        payload = await AdminPeerClient(
            base_url=settings.sourcing_base_url, audience="inroad-sourcing"
        ).request("GET", f"/internal/admin/research-runs/{run_id}", scope="admin:read")
        diagnostics.sourcing_run = AdminSourcingRun.model_validate(payload)
    except AdminPeerError as exc:
        diagnostics.sourcing_run_unavailable = exc.code
    except ValidationError:
        diagnostics.sourcing_run_unavailable = "admin_peer_invalid_response"


def _errors(value: Any) -> list[AdminServiceError]:
    out = []
    for category, message in _dict(value).items():
        text = _text(message)
        if not text:
            continue
        match = _ERROR_TYPE.search(text)
        error_type = match.group(1) if match else None
        fix, fix_settings = _fix(str(category), error_type)
        out.append(
            AdminServiceError(
                category=str(category),
                service="inroad-sourcing",
                component=_COMPONENTS.get(str(category), _DEFAULT_COMPONENT),
                message=text,
                error_type=error_type,
                explanation=_EXPLANATIONS.get(error_type or ""),
                fix=fix,
                fix_settings=fix_settings,
            )
        )
    return out


def _coverage(value: Any) -> list[AdminCoverageItem]:
    out = []
    for category, item in _dict(value).items():
        if not isinstance(item, dict) or not isinstance(item.get("status"), str):
            continue
        out.append(
            AdminCoverageItem(
                category=str(category),
                status=item["status"],
                items=int(item.get("items") or 0),
                reason=_text(item.get("reason")),
                fresh_until=_when(item.get("fresh_until")),
            )
        )
    return out


def _models(model: type[_Model], value: Any) -> list[_Model]:
    out: list[_Model] = []
    for item in _list(value):
        if not isinstance(item, dict):
            continue
        try:
            out.append(model.model_validate(item))
        except ValidationError:
            continue
    return out


def _dict(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _list(value: Any) -> list:
    return value if isinstance(value, list) else []


def _text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text[:_MAX_TEXT] if text else None


def _when(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
