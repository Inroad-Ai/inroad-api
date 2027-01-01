from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import require_user_id
from app.core.rate_limit import limit_by_user
from app.core.rate_limit_policies import FOUNDER_RUN_PER_USER
from app.db.session import get_db
from app.journeys.founder import search_controls
from app.pipelines.founder_customers.schemas.founder import FounderRun
from app.pipelines.founder_customers.schemas.search_controls import (
    FindMoreIn,
    FounderAlertList,
    LikeCompanyIn,
    SearchSettingsIn,
    SearchSettingsOut,
)
from app.schemas.pipeline import PipelineRunOut

router = APIRouter(prefix="/api/goals/{goal_id}/founder", tags=["founder"])


@router.post("/products/{product_id}/customers/{run_id}/stop", response_model=FounderRun)
async def stop_search(
    goal_id: UUID,
    product_id: UUID,
    run_id: UUID,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> FounderRun:
    """Ends the search and keeps what it has found so far."""
    return await search_controls.stop_search(
        db, user_id=user_id, goal_id=goal_id, product_id=product_id, run_id=run_id
    )


@router.post(
    "/products/{product_id}/customers/like",
    response_model=PipelineRunOut,
    status_code=201,
    dependencies=[Depends(limit_by_user(FOUNDER_RUN_PER_USER))],
)
async def search_like(
    goal_id: UUID,
    product_id: UUID,
    body: LikeCompanyIn,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> PipelineRunOut:
    """A search for companies like the one named."""
    run = await search_controls.start_like(
        db, user_id=user_id, goal_id=goal_id, product_id=product_id, company=body.company
    )
    return PipelineRunOut.model_validate(run)


@router.post(
    "/products/{product_id}/customers/more",
    response_model=PipelineRunOut,
    status_code=201,
    dependencies=[Depends(limit_by_user(FOUNDER_RUN_PER_USER))],
)
async def find_more(
    goal_id: UUID,
    product_id: UUID,
    body: FindMoreIn,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> PipelineRunOut:
    """More competitors, more investors, or a check of the companies nobody
    checked. It reads back like any search, and joins the same lists."""
    run = await search_controls.find_more(
        db, user_id=user_id, goal_id=goal_id, product_id=product_id, task=body.task
    )
    return PipelineRunOut.model_validate(run)


@router.get("/products/{product_id}/search-settings", response_model=SearchSettingsOut)
async def get_search_settings(
    goal_id: UUID,
    product_id: UUID,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> SearchSettingsOut:
    return await search_controls.get_settings(
        db, user_id=user_id, goal_id=goal_id, product_id=product_id
    )


@router.put("/products/{product_id}/search-settings", response_model=SearchSettingsOut)
async def save_search_settings(
    goal_id: UUID,
    product_id: UUID,
    body: SearchSettingsIn,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> SearchSettingsOut:
    return await search_controls.save_settings(
        db, user_id=user_id, goal_id=goal_id, product_id=product_id, body=body
    )


@router.get("/search-alerts", response_model=FounderAlertList)
async def list_search_alerts(
    goal_id: UUID,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> FounderAlertList:
    """New companies found for watched products, the newest first."""
    return await search_controls.list_alerts(db, user_id=user_id, goal_id=goal_id)
