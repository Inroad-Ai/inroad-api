"""Discover query cards. HTTP only: the work is in services/discover_queries.py."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import require_user_id
from app.db.session import get_db
from app.schemas.discover import DiscoverQueryOut, DiscoverQueryResultsIn, DiscoverQueryResultsOut
from app.services import discover_queries as discover_service

router = APIRouter(prefix="/api/discover", tags=["discover"])


@router.get("/queries", response_model=list[DiscoverQueryOut])
async def list_queries(
    category: str | None = Query(default=None, max_length=40),
    _user_id: UUID = Depends(require_user_id),
) -> list[DiscoverQueryOut]:
    return await discover_service.list_queries(category)


@router.post("/query-results", response_model=DiscoverQueryResultsOut)
async def query_results(
    body: DiscoverQueryResultsIn,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> DiscoverQueryResultsOut:
    profile = await discover_service.profile_for(db, user_id)
    return await discover_service.run_query(user_id, body.slug, body.limit, profile=profile)
