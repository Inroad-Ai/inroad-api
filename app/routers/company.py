"""HTTP layer for the /api/v2 companies endpoints."""

from __future__ import annotations

from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth_native import require_user_id
from app.db.session import get_db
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
from app.services import company as company_service
from app.services.research import run_research
from app.utils.domain import is_valid_domain, normalize_domain

router = APIRouter(prefix="/api/v2/companies", tags=["companies-v2"])


@router.get("", response_model=CompanyListResponse)
async def list_companies(
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
    search: Optional[str] = Query(
        default=None, max_length=253, description="Substring match on domain"
    ),
    stage: Optional[CompanyStage] = Query(default=None),
    sort: CompanySort = Query(default=CompanySort.updated_desc),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=100),
) -> CompanyListResponse:
    return await company_service.list_companies(
        db,
        user_id=user_id,
        search=search,
        stage=stage.value if stage else None,
        sort=sort,
        page=page,
        page_size=page_size,
    )


@router.get("/overview", response_model=OverviewStats)
async def get_overview(
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
    contacted_window_days: int = Query(default=14, ge=1, le=365),
) -> OverviewStats:
    return await company_service.get_overview_stats(
        db, user_id=user_id, contacted_window_days=contacted_window_days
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
    user_id: UUID = Depends(require_user_id),
) -> CompanyDossier:
    """Preview only. Saving is a separate POST with the dossier this returns."""
    normalized = normalize_domain(domain)
    if not is_valid_domain(normalized):
        raise HTTPException(status_code=422, detail=f"Not a usable domain: {domain!r}")
    return await run_research(normalized, user_id=user_id)


@router.post("", response_model=CompanyOut, status_code=201)
async def save_company(
    body: CreateOrUpdateCompany,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> CompanyOut:
    """Persists the dossier the caller already has rather than re-fetching:
    what the user reviewed is what gets saved."""
    company = await company_service.save_research_result(
        db, user_id=user_id, dossier=body.dossier
    )
    return CompanyOut.model_validate(company)


@router.get("/{company_id}", response_model=CompanyDetail)
async def get_company(
    company_id: UUID,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> CompanyDetail:
    return await company_service.get_company_detail(
        db, user_id=user_id, company_id=company_id
    )


@router.patch("/{company_id}/stage", response_model=CompanyOut)
async def update_company_stage(
    company_id: UUID,
    body: StageUpdate,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> CompanyOut:
    company = await company_service.update_stage(
        db, user_id=user_id, company_id=company_id, new_stage=body.stage
    )
    return CompanyOut.model_validate(company)


@router.patch("/{company_id}", response_model=CompanyOut)
async def update_company(
    company_id: UUID,
    body: CompanyUpdate,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> CompanyOut:
    company = await company_service.update_notes(
        db, user_id=user_id, company_id=company_id, notes=body.notes
    )
    return CompanyOut.model_validate(company)
