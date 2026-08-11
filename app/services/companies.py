"""Business logic for the companies list. Doesn't know it's running behind
FastAPI: takes plain values, returns a Pydantic response model."""

from __future__ import annotations

from typing import Optional

from app.db import companies as companies_db
from app.schemas.company import CompanyListResponse, CompanyOut, CompanySort


async def list_companies(
    *,
    token: str,
    search: Optional[str],
    stage: Optional[str],
    sort: CompanySort,
    page: int,
    page_size: int,
) -> CompanyListResponse:
    rows, total = await companies_db.list_companies(
        token=token,
        search=search,
        stage=stage,
        sort=sort,
        page=page,
        page_size=page_size,
    )
    return CompanyListResponse(
        items=[CompanyOut.model_validate(row) for row in rows],
        page=page,
        page_size=page_size,
        total=total,
    )
