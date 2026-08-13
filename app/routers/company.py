"""HTTP layer for the /api/v2 companies endpoints.

Reads and updates only. There is no POST here: companies are still created
by the Supabase-backed research write path in routers/companies.py, since
creation writes a research_runs row and research_runs has not migrated yet.
"""

from __future__ import annotations

from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth_native import require_user_id
from app.db.session import get_db
from app.schemas.company import (
    CompanyListResponse,
    CompanyOut,
    CompanySort,
    CompanyStage,
    CompanyUpdate,
    OverviewStats,
    StageUpdate,
)
from app.services import company as company_service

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


@router.get("/{company_id}", response_model=CompanyOut)
async def get_company(
    company_id: UUID,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> CompanyOut:
    """The saved row only. The research trail the Supabase-era detail endpoint
    also returned comes from research_runs, which migrates separately."""
    company = await company_service.get_company(db, user_id=user_id, company_id=company_id)
    return CompanyOut.model_validate(company)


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
