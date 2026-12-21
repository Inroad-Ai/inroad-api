"""Discover query cards. HTTP only: the work is in services/discover_queries.py."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.arq_pool import get_arq_pool
from app.core.auth import require_user_id
from app.core.rate_limit import limit_by_user
from app.core.rate_limit_policies import CHIP_LIVE_SEARCH_PER_USER
from app.db.session import get_db
from app.schemas.discover import (
    ChipsOut,
    DiscoverQueryOut,
    DiscoverQueryResultsIn,
    DiscoverQueryResultsOut,
    LiveSearchIn,
    LiveSearchOut,
    LiveSearchStarted,
    SaveResultsIn,
    SaveResultsOut,
)
from app.services import chip_live_search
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
        filters = await discover_service.resolve_filters(db, user_id, body.slug)
    profile = await discover_service.profile_for(db, user_id)
    return await discover_service.run_query(
        user_id, body.slug, body.limit, profile=profile, filters=filters, refresh=body.refresh
    )


@router.post(
    "/query-results/live-search",
    response_model=LiveSearchStarted,
    dependencies=[Depends(limit_by_user(CHIP_LIVE_SEARCH_PER_USER))],
)
async def start_live_search(
    body: LiveSearchIn,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> LiveSearchStarted:
    filters = await discover_service.resolve_filters(db, user_id, body.slug)
    run_id = await chip_live_search.start(get_arq_pool(), user_id, filters)
    return LiveSearchStarted(run_id=run_id)


@router.get("/query-results/live-search/{run_id}", response_model=LiveSearchOut)
async def poll_live_search(run_id: UUID, user_id: UUID = Depends(require_user_id)) -> LiveSearchOut:
    return await chip_live_search.read(get_arq_pool(), user_id, run_id)


@router.post("/query-results/save", response_model=SaveResultsOut)
async def save_results(
    body: SaveResultsIn,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> SaveResultsOut:
    return await discover_service.save_results(db, user_id, body)
