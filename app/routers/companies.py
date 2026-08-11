"""HTTP layer for the companies endpoints.

Parses and validates the request, calls the service, returns the response.
No business logic and no direct db/ access here - that's
app.services.companies / app.db.companies.
"""

from __future__ import annotations

from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query

from app.core.auth import AuthContext, require_auth_context, require_bearer_token
from app.schemas.company import (
    CompanyDetail,
    CompanyListResponse,
    CompanyOut,
    CompanySort,
    CompanyStage,
    CompanyUpdate,
    CreateOrUpdateCompany,
    OverviewStats,
    StageUpdate,
)
from app.schemas.dossier import CompanyDossier
from app.services import companies as companies_service
from app.services.research import run_research
from app.utils.domain import is_valid_domain, normalize_domain

router = APIRouter(prefix="/api/companies", tags=["companies"])


@router.get("", response_model=CompanyListResponse)
async def list_companies(
    auth: AuthContext = Depends(require_auth_context),
    search: Optional[str] = Query(
        default=None, max_length=253, description="Substring match on domain"
    ),
    stage: Optional[CompanyStage] = Query(default=None),
    sort: CompanySort = Query(default=CompanySort.updated_desc),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=100),
) -> CompanyListResponse:
    return await companies_service.list_companies(
        token=auth.token,
        user_id=auth.user_id,
        search=search,
        stage=stage.value if stage else None,
        sort=sort,
        page=page,
        page_size=page_size,
    )


@router.get("/overview", response_model=OverviewStats)
async def get_overview(
    auth: AuthContext = Depends(require_auth_context),
    contacted_window_days: int = Query(default=14, ge=1, le=365),
) -> OverviewStats:
    return await companies_service.get_overview_stats(
        token=auth.token,
        user_id=auth.user_id,
        contacted_window_days=contacted_window_days,
    )


@router.post("/research", response_model=CompanyDossier)
async def research_domain(
    domain: str = Query(
        ...,
        min_length=3,
        max_length=253,
        description="Company domain, e.g. stripe.com. URLs are accepted and normalized.",
        examples=["stripe.com"],
    ),
    token: str = Depends(require_bearer_token),
) -> CompanyDossier:
    """Runs the Research Fetcher and returns the dossier for preview. Does
    NOT save anything - saving to the pipeline is a separate, deliberate
    action the frontend takes by calling POST /companies with the dossier
    this returns. Auth is required (this sits behind the dashboard), but the
    token is only used to authenticate the caller here, not to touch the
    database."""
    normalized = normalize_domain(domain)
    if not is_valid_domain(normalized):
        raise HTTPException(status_code=422, detail=f"Not a usable domain: {domain!r}")
    return await run_research(normalized)


@router.post("", response_model=CompanyOut, status_code=201)
async def save_company(
    body: CreateOrUpdateCompany,
    auth: AuthContext = Depends(require_auth_context),
) -> CompanyOut:
    """Explicit save-to-pipeline: persists a dossier the caller already has
    (from POST /companies/research) rather than re-fetching it. Re-fetching
    here would double the outbound calls to news/greenhouse/lever for every
    save and could persist different data than what the user actually saw
    and clicked "save" on - the dossier the user reviewed is the one that
    gets saved."""
    return await companies_service.save_research_result(
        token=auth.token, user_id=auth.user_id, dossier=body.dossier
    )


@router.get("/{company_id}", response_model=CompanyDetail)
async def get_company(
    company_id: UUID,
    auth: AuthContext = Depends(require_auth_context),
) -> CompanyDetail:
    return await companies_service.get_company(
        token=auth.token, user_id=auth.user_id, company_id=str(company_id)
    )


@router.patch("/{company_id}/stage", response_model=CompanyOut)
async def update_company_stage(
    company_id: UUID,
    body: StageUpdate,
    auth: AuthContext = Depends(require_auth_context),
) -> CompanyOut:
    return await companies_service.update_stage(
        token=auth.token,
        user_id=auth.user_id,
        company_id=str(company_id),
        new_stage=body.stage,
    )


@router.patch("/{company_id}", response_model=CompanyOut)
async def update_company(
    company_id: UUID,
    body: CompanyUpdate,
    auth: AuthContext = Depends(require_auth_context),
) -> CompanyOut:
    return await companies_service.update_company(
        token=auth.token,
        user_id=auth.user_id,
        company_id=str(company_id),
        notes=body.notes,
    )
