"""HTTP layer for the research endpoints.

Parses and validates the request, calls the service, returns the response.
No business logic and no direct db/ access here - that's app.services.research.
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query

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
) -> CompanyDossier:
    normalized = normalize_domain(domain)
    if not is_valid_domain(normalized):
        raise HTTPException(status_code=422, detail=f"Not a usable domain: {domain!r}")

    # Always 200: a partial dossier is a successful response with nulls in it,
    # not an error. `partial` and `errors` tell the caller what is missing.
    return await run_research(normalized)


@router.get("/history", response_model=list[CompanyDossier])
async def research_history() -> list[CompanyDossier]:
    return get_recent_history()
