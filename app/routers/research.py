"""HTTP layer for the research endpoints."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query

from app.core.auth_native import require_user_id
from app.schemas.dossier import CompanyDossier
from app.services.research import get_recent_history, run_research
from app.utils.domain import is_valid_domain, normalize_domain

router = APIRouter(prefix="/api/research", tags=["research"])


@router.get("", response_model=CompanyDossier)
async def research(
    domain: str = Query(
        ...,
        min_length=3,
        max_length=253,
        description="Company domain, e.g. stripe.com. URLs are accepted and normalized.",
        examples=["stripe.com"],
    ),
    user_id: UUID = Depends(require_user_id),
) -> CompanyDossier:
    """Preview only. The run is attributed to the caller so it shows up in
    their history, but nothing is persisted."""
    normalized = normalize_domain(domain)
    if not is_valid_domain(normalized):
        raise HTTPException(status_code=422, detail=f"Not a usable domain: {domain!r}")

    # Always 200: a partial dossier is a success with nulls in it, not an error.
    return await run_research(normalized, user_id=user_id)


@router.get("/history", response_model=list[CompanyDossier])
async def research_history(
    user_id: UUID = Depends(require_user_id),
) -> list[CompanyDossier]:
    return get_recent_history(user_id)
