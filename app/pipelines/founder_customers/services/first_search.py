"""The first search of a product a founder added by its website alone. It
starts here, once the site is read, so the founder can close the page."""

from __future__ import annotations

import logging
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.db import pipeline_run as pipeline_run_db
from app.journeys.founder import service as founder_service
from app.journeys.founder.schemas import FounderIntent, FounderProductIn
from app.models.pipeline_run import PipelineRun
from app.pipelines.founder_customers.schemas.product_read import ProductReadResult
from app.pipelines.founder_customers.services import founder_runs, product_fill, product_reads

logger = logging.getLogger(__name__)


async def start_after_read(
    db: AsyncSession, *, user_id: UUID, run: PipelineRun, result: ProductReadResult
) -> None:
    """Does nothing for a product that is already filled in or was searched
    before. A failure leaves the read as it is: the web app then shows what is
    missing and offers the same start."""
    if not product_reads.wants_search(run) or result.product is None or run.goal_id is None:
        return
    goal_id, product_id = run.goal_id, UUID(run.subject)
    try:
        product = await founder_service.get_product(
            db, user_id=user_id, goal_id=goal_id, product_id=product_id
        )
        saved = FounderIntent.model_validate(product.intent)
        searched = await pipeline_run_db.get_latest_run(
            db,
            user_id=user_id,
            goal_id=goal_id,
            kind=founder_runs.KIND,
            subject=str(product_id),
        )
        if not saved.missing() or searched is not None:
            return
        filled = product_fill.fill(saved, result.product, product_reads.website_of(run))
        if filled is None:
            return
        await founder_service.update_product(
            db,
            user_id=user_id,
            goal_id=goal_id,
            product_id=product_id,
            body=FounderProductIn(intent=filled),
        )
        await founder_service.start_run(db, user_id=user_id, goal_id=goal_id, product_id=product_id)
    except Exception:  # noqa: BLE001 - the read is saved; the web app offers the start again
        await db.rollback()
        logger.warning("first search not started for product %s", product_id, exc_info=True)
