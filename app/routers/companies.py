"""HTTP layer for the companies endpoints.

Parses and validates the request, calls the service, returns the response.
No business logic and no direct db/ access here - that's
app.services.companies / app.db.companies.
"""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, Query

from app.core.auth import require_bearer_token
from app.schemas.company import CompanyListResponse, CompanySort, CompanyStage
from app.services.companies import list_companies as list_companies_service

router = APIRouter(prefix="/api/companies", tags=["companies"])


@router.get("", response_model=CompanyListResponse)
async def list_companies(
    token: str = Depends(require_bearer_token),
    search: Optional[str] = Query(
        default=None, max_length=253, description="Substring match on domain"
    ),
    stage: Optional[CompanyStage] = Query(default=None),
    sort: CompanySort = Query(default=CompanySort.updated_desc),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=100),
) -> CompanyListResponse:
    return await list_companies_service(
        token=token,
        search=search,
        stage=stage.value if stage else None,
        sort=sort,
        page=page,
        page_size=page_size,
    )
