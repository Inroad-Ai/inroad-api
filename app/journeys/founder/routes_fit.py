"""The founder's own checks for one product ("How we choose")."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import require_user_id
from app.core.rate_limit import limit_by_user
from app.core.rate_limit_policies import FOUNDER_WRITE_PER_USER
from app.db.session import get_db
from app.journeys.founder import service
from app.journeys.founder.schemas import FounderIntent
from app.pipelines.founder_customers.db import founder_check_sets as checks_db
from app.pipelines.founder_customers.schemas.fit import FounderChecksIn, FounderChecksOut
from app.pipelines.founder_customers.services import founder_checks

router = APIRouter()
PATH = "/products/{product_id}/checks"


async def _works_with(db: AsyncSession, *, user_id: UUID, goal_id: UUID, product_id: UUID):
    product = await service.get_product(db, user_id=user_id, goal_id=goal_id, product_id=product_id)
    intent = FounderIntent.model_validate(product.intent)
    return intent.product.works_with if intent.product else []


@router.get(PATH, response_model=FounderChecksOut)
async def get_checks(
    goal_id: UUID,
    product_id: UUID,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> FounderChecksOut:
    works_with = await _works_with(db, user_id=user_id, goal_id=goal_id, product_id=product_id)
    return await founder_checks.checks_of(
        db, user_id=user_id, product_id=product_id, works_with=works_with
    )


@router.put(
    PATH,
    response_model=FounderChecksOut,
    dependencies=[Depends(limit_by_user(FOUNDER_WRITE_PER_USER))],
)
async def save_checks(
    goal_id: UUID,
    product_id: UUID,
    body: FounderChecksIn,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> FounderChecksOut:
    await service.get_product(db, user_id=user_id, goal_id=goal_id, product_id=product_id)
    await checks_db.save_checks(
        db,
        user_id=user_id,
        product_id=product_id,
        checks=[check.model_dump(mode="json") for check in body.checks],
    )
    return FounderChecksOut(checks=body.checks, saved=True)
