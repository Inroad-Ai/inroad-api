"""Discover query cards. HTTP only: the work is in services/discover_queries.py."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import require_user_id
from app.core.errors import AppError
from app.db.session import get_db
from app.schemas.discover import (
    ChipsOut,
    DiscoverQueryOut,
    DiscoverQueryResultsIn,
    DiscoverQueryResultsOut,
)
from app.services import discover_queries as discover_service
from app.services.profile_chips import PROFILE_PREFIX

router = APIRouter(prefix="/api/discover", tags=["discover"])


@router.get("/queries", response_model=list[DiscoverQueryOut])
async def list_queries(
    category: str | None = Query(default=None, max_length=40),
    _user_id: UUID = Depends(require_user_id),
) -> list[DiscoverQueryOut]:
    return await discover_service.list_queries(category)


@router.get("/chips", response_model=ChipsOut)
async def list_chips(
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> ChipsOut:
    return await discover_service.list_chips(db, user_id)


@router.post("/query-results", response_model=DiscoverQueryResultsOut)
async def query_results(
    body: DiscoverQueryResultsIn,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> DiscoverQueryResultsOut:
    filters = None
    if body.slug.startswith(PROFILE_PREFIX):
        filters = await discover_service.profile_chip_filters(db, user_id, body.slug)
        if filters is None:
            raise AppError("query_not_found", "No such discover query.", status_code=404)
    profile = await discover_service.profile_for(db, user_id)
    return await discover_service.run_query(
        user_id, body.slug, body.limit, profile=profile, filters=filters
    )
