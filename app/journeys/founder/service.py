from __future__ import annotations

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.goals import db as goals_db
from app.goals import runs as goal_runs
from app.goals import service as goals_service
from app.journeys.founder.schemas import (
    KIND_OF_REASON,
    MAX_LEFT_OUT,
    FounderIntent,
    FounderProductIn,
    FounderProductListOut,
    FounderProductOut,
    NotAFitIn,
)
from app.models.goal import Goal
from app.models.pipeline_run import PipelineRun
from app.pipelines.founder_customers.core.errors import (
    FounderProductIncomplete,
    FounderProductLimit,
    FounderProductNotFound,
)
from app.pipelines.founder_customers.db import founder_products as products_db
from app.pipelines.founder_customers.models.founder_product import FounderProduct
from app.pipelines.founder_customers.schemas.founder import FounderRun, NotAFit
from app.pipelines.founder_customers.schemas.product_read import ProductReadRun
from app.pipelines.founder_customers.services import founder_runs, left_out, product_reads

JOURNEY = "founder"
# Each product runs its own searches, which spend Olostep and LLM credits.
MAX_PRODUCTS = 10


async def _founder_goal(db: AsyncSession, *, user_id: UUID, goal_id: UUID) -> Goal:
    goal = await goals_service.get_goal(db, user_id=user_id, goal_id=goal_id)
    if goal.journey != JOURNEY:
        raise AppError("goal_not_found", "Goal not found", status_code=404)
    return goal


async def _adopt_goal_intent(db: AsyncSession, *, user_id: UUID, goal: Goal) -> None:
    """Onboarding and POST /api/goals save the first product on the goal; it
    becomes the goal's first product row the first time products are read."""
    if not goal.intent:
        return
    await goals_db.lock_user_goals(db, user_id=user_id)
    if await products_db.count_products(db, user_id=user_id, goal_id=goal.id) == 0:
        intent = FounderIntent.model_validate(goal.intent).model_dump(mode="json")
        await products_db.create_product(db, user_id=user_id, goal_id=goal.id, intent=intent)
    await goals_db.update_goal(db, user_id=user_id, goal_id=goal.id, values={"intent": {}})


async def list_products(db: AsyncSession, *, user_id: UUID, goal_id: UUID) -> FounderProductListOut:
    goal = await _founder_goal(db, user_id=user_id, goal_id=goal_id)
    await _adopt_goal_intent(db, user_id=user_id, goal=goal)
    products = await products_db.list_products(db, user_id=user_id, goal_id=goal.id)
    return FounderProductListOut(
        items=[FounderProductOut.model_validate(p) for p in products], max_products=MAX_PRODUCTS
    )


async def get_product(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, product_id: UUID
) -> FounderProduct:
    await _founder_goal(db, user_id=user_id, goal_id=goal_id)
    product = await products_db.get_product(
        db, user_id=user_id, goal_id=goal_id, product_id=product_id
    )
    if product is None:
        raise FounderProductNotFound()
    return product


async def create_product(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, body: FounderProductIn
) -> FounderProduct:
    goal = await _founder_goal(db, user_id=user_id, goal_id=goal_id)
    await _adopt_goal_intent(db, user_id=user_id, goal=goal)
    await goals_db.lock_user_goals(db, user_id=user_id)
    if await products_db.count_products(db, user_id=user_id, goal_id=goal.id) >= MAX_PRODUCTS:
        raise FounderProductLimit(MAX_PRODUCTS)
    return await products_db.create_product(
        db, user_id=user_id, goal_id=goal.id, intent=body.intent.model_dump(mode="json")
    )


async def update_product(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, product_id: UUID, body: FounderProductIn
) -> FounderProduct:
    current = await get_product(db, user_id=user_id, goal_id=goal_id, product_id=product_id)
    stored = FounderIntent.model_validate(current.intent)
    intent = body.intent.model_copy(update={"not_a_fit": stored.not_a_fit})
    return await _save_intent(
        db, user_id=user_id, goal_id=goal_id, product_id=product_id, intent=intent
    )


async def _save_intent(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, product_id: UUID, intent: FounderIntent
) -> FounderProduct:
    product = await products_db.update_product(
        db,
        user_id=user_id,
        goal_id=goal_id,
        product_id=product_id,
        values={"intent": intent.model_dump(mode="json")},
    )
    if product is None:
        raise FounderProductNotFound()
    return product


async def mark_not_a_fit(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, product_id: UUID, body: NotAFitIn
) -> FounderProduct:
    """Takes the company out of the list, keeps the next search from returning
    it, and stops any email still waiting to go to it."""
    await goals_db.lock_user_goals(db, user_id=user_id)
    product = await get_product(db, user_id=user_id, goal_id=goal_id, product_id=product_id)
    intent = FounderIntent.model_validate(product.intent)
    others = [
        left for left in intent.not_a_fit if left.name.casefold() != body.name.strip().casefold()
    ]
    if len(others) >= MAX_LEFT_OUT:
        raise AppError(
            "left_out_full",
            "You have left out as many companies as we can keep. Put some back first.",
            status_code=409,
        )
    exclude = intent.exclude
    kind = KIND_OF_REASON.get(body.reason)
    if body.leave_out_kind and kind and kind not in exclude.kinds:
        exclude = exclude.model_copy(update={"kinds": [*exclude.kinds, kind]})
    left = NotAFit(name=body.name, reason=body.reason)
    saved = await _save_intent(
        db,
        user_id=user_id,
        goal_id=goal_id,
        product_id=product_id,
        intent=intent.model_copy(update={"not_a_fit": [*others, left], "exclude": exclude}),
    )
    await left_out.stop_queued(
        db, user_id=user_id, goal_id=goal_id, product_id=product_id, name=left.name
    )
    await db.refresh(saved)
    return saved


async def put_back(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, product_id: UUID, name: str
) -> FounderProduct:
    await goals_db.lock_user_goals(db, user_id=user_id)
    product = await get_product(db, user_id=user_id, goal_id=goal_id, product_id=product_id)
    intent = FounderIntent.model_validate(product.intent)
    kept = [left for left in intent.not_a_fit if left.name.casefold() != name.strip().casefold()]
    return await _save_intent(
        db,
        user_id=user_id,
        goal_id=goal_id,
        product_id=product_id,
        intent=intent.model_copy(update={"not_a_fit": kept}),
    )


async def delete_product(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, product_id: UUID
) -> None:
    """The product's runs stay in pipeline_runs, so its history is not lost."""
    await _founder_goal(db, user_id=user_id, goal_id=goal_id)
    if not await products_db.delete_product(
        db, user_id=user_id, goal_id=goal_id, product_id=product_id
    ):
        raise FounderProductNotFound()


async def start_run(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, product_id: UUID, limit: int | None = None
) -> PipelineRun:
    """Searches for this product as it is saved now, keeping at most `limit` companies."""
    product = await get_product(db, user_id=user_id, goal_id=goal_id, product_id=product_id)
    intent = FounderIntent.model_validate(product.intent)
    missing = intent.missing()
    if missing:
        raise FounderProductIncomplete(missing)
    return await founder_runs.start_run(
        db,
        user_id=user_id,
        goal_id=goal_id,
        product_id=product.id,
        profile=intent.to_profile(),
        limit=limit,
    )


async def get_run(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, product_id: UUID, run_id: UUID
) -> FounderRun:
    await get_product(db, user_id=user_id, goal_id=goal_id, product_id=product_id)
    run = await goal_runs.get_goal_run(db, user_id=user_id, goal_id=goal_id, run_id=run_id)
    if run.subject != str(product_id):
        raise FounderProductNotFound()
    return await founder_runs.read_run(db, user_id=user_id, run=run)


async def get_latest_run(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, product_id: UUID
) -> FounderRun:
    await get_product(db, user_id=user_id, goal_id=goal_id, product_id=product_id)
    run = await goal_runs.get_latest_goal_run(
        db, user_id=user_id, goal_id=goal_id, kind=founder_runs.KIND, subject=str(product_id)
    )
    return await founder_runs.read_run(db, user_id=user_id, run=run)


async def start_product_read(
    db: AsyncSession,
    *,
    user_id: UUID,
    goal_id: UUID,
    product_id: UUID,
    website: str,
    then_search: bool = False,
) -> PipelineRun:
    """Reads the founder's own website to suggest this product's rows."""
    product = await get_product(db, user_id=user_id, goal_id=goal_id, product_id=product_id)
    return await product_reads.start_read(
        db,
        user_id=user_id,
        goal_id=goal_id,
        product_id=product.id,
        website=website,
        then_search=then_search,
    )


async def get_latest_product_read(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, product_id: UUID
) -> ProductReadRun:
    await get_product(db, user_id=user_id, goal_id=goal_id, product_id=product_id)
    run = await goal_runs.get_latest_goal_run(
        db, user_id=user_id, goal_id=goal_id, kind=product_reads.KIND, subject=str(product_id)
    )
    return await product_reads.read_run(db, user_id=user_id, run=run)


async def mark_brief_requested(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, product_id: UUID
) -> None:
    await _founder_goal(db, user_id=user_id, goal_id=goal_id)
    if not await products_db.mark_brief_requested(
        db, user_id=user_id, goal_id=goal_id, product_id=product_id
    ):
        raise FounderProductNotFound()


async def brief_product(db: AsyncSession, *, user_id: UUID, goal_id: UUID) -> FounderProduct | None:
    """The product the goal's market brief is about: the one it was last asked
    for, else the first."""
    goal = await _founder_goal(db, user_id=user_id, goal_id=goal_id)
    await _adopt_goal_intent(db, user_id=user_id, goal=goal)
    products = await products_db.list_products(db, user_id=user_id, goal_id=goal.id)
    asked = [p for p in products if p.brief_requested_at is not None]
    if asked:
        return max(asked, key=lambda p: p.brief_requested_at)
    return products[0] if products else None
