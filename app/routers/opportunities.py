"""The Opportunities page. HTTP only: the work is in
services/opportunities.py."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import require_user_id
from app.db.session import get_db
from app.schemas.opportunities import OpportunitiesOut
from app.services import opportunities as opportunities_service

router = APIRouter(prefix="/api/opportunities", tags=["opportunities"])


@router.get("", response_model=OpportunitiesOut)
async def list_opportunities(
    limit: int = Query(default=25, ge=1, le=100),
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> OpportunitiesOut:
    return await opportunities_service.list_opportunities(db, user_id=user_id, limit=limit)
