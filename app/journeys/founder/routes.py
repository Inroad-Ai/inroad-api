from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import require_user_id
from app.core.rate_limit import limit_by_user
from app.core.rate_limit_policies import FOUNDER_RUN_PER_USER
from app.db.session import get_db
from app.journeys.founder import service
from app.journeys.founder.schemas import (
    FounderProductIn,
    FounderProductListOut,
    FounderProductOut,
    NotAFitIn,
)
from app.pipelines.founder_customers.schemas.founder import FounderRun
from app.pipelines.founder_customers.schemas.product_read import ProductReadAsk, ProductReadRun
from app.schemas.pipeline import PipelineRunOut

router = APIRouter(prefix="/api/goals/{goal_id}/founder/products", tags=["founder"])


@router.get("", response_model=FounderProductListOut)
async def list_products(
    goal_id: UUID,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> FounderProductListOut:
    return await service.list_products(db, user_id=user_id, goal_id=goal_id)


@router.post("", response_model=FounderProductOut, status_code=201)
async def create_product(
    goal_id: UUID,
    body: FounderProductIn,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> FounderProductOut:
    product = await service.create_product(db, user_id=user_id, goal_id=goal_id, body=body)
    return FounderProductOut.model_validate(product)


@router.get("/{product_id}", response_model=FounderProductOut)
async def get_product(
    goal_id: UUID,
    product_id: UUID,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> FounderProductOut:
    product = await service.get_product(db, user_id=user_id, goal_id=goal_id, product_id=product_id)
    return FounderProductOut.model_validate(product)


@router.put("/{product_id}", response_model=FounderProductOut)
async def update_product(
    goal_id: UUID,
    product_id: UUID,
    body: FounderProductIn,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> FounderProductOut:
    product = await service.update_product(
        db, user_id=user_id, goal_id=goal_id, product_id=product_id, body=body
    )
    return FounderProductOut.model_validate(product)


@router.delete("/{product_id}", status_code=204)
async def delete_product(
    goal_id: UUID,
    product_id: UUID,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> Response:
    await service.delete_product(db, user_id=user_id, goal_id=goal_id, product_id=product_id)
    return Response(status_code=204)


@router.put("/{product_id}/not-a-fit", response_model=FounderProductOut)
async def mark_not_a_fit(
    goal_id: UUID,
    product_id: UUID,
    body: NotAFitIn,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> FounderProductOut:
    """Leaves one company out of this product's list and later searches."""
    product = await service.mark_not_a_fit(
        db, user_id=user_id, goal_id=goal_id, product_id=product_id, body=body
    )
    return FounderProductOut.model_validate(product)


@router.delete("/{product_id}/not-a-fit", response_model=FounderProductOut)
async def put_back(
    goal_id: UUID,
    product_id: UUID,
    name: str = Query(min_length=1, max_length=200),
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> FounderProductOut:
    product = await service.put_back(
        db, user_id=user_id, goal_id=goal_id, product_id=product_id, name=name
    )
    return FounderProductOut.model_validate(product)


@router.post(
    "/{product_id}/customers",
    response_model=PipelineRunOut,
    status_code=201,
    dependencies=[Depends(limit_by_user(FOUNDER_RUN_PER_USER))],
)
async def start_search(
    goal_id: UUID,
    product_id: UUID,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> PipelineRunOut:
    run = await service.start_run(db, user_id=user_id, goal_id=goal_id, product_id=product_id)
    return PipelineRunOut.model_validate(run)


@router.get("/{product_id}/customers/latest", response_model=FounderRun)
async def get_latest_search(
    goal_id: UUID,
    product_id: UUID,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> FounderRun:
    return await service.get_latest_run(db, user_id=user_id, goal_id=goal_id, product_id=product_id)


@router.get("/{product_id}/customers/{run_id}", response_model=FounderRun)
async def get_search(
    goal_id: UUID,
    product_id: UUID,
    run_id: UUID,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> FounderRun:
    return await service.get_run(
        db, user_id=user_id, goal_id=goal_id, product_id=product_id, run_id=run_id
    )


@router.post(
    "/{product_id}/product-read",
    response_model=PipelineRunOut,
    status_code=201,
    dependencies=[Depends(limit_by_user(FOUNDER_RUN_PER_USER))],
)
async def start_product_read(
    goal_id: UUID,
    product_id: UUID,
    body: ProductReadAsk,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> PipelineRunOut:
    """Reads the founder's own website; the rows it suggests come back on GET /latest."""
    run = await service.start_product_read(
        db,
        user_id=user_id,
        goal_id=goal_id,
        product_id=product_id,
        website=str(body.website),
        then_search=body.then_search,
    )
    return PipelineRunOut.model_validate(run)


@router.get("/{product_id}/product-read/latest", response_model=ProductReadRun)
async def get_latest_product_read(
    goal_id: UUID,
    product_id: UUID,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> ProductReadRun:
    return await service.get_latest_product_read(
        db, user_id=user_id, goal_id=goal_id, product_id=product_id
    )
