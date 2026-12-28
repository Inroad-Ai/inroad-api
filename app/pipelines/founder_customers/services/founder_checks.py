"""A product's checks, and rating a run's customers against them."""

from __future__ import annotations

from contextlib import suppress
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.pipeline_run import PipelineRun
from app.pipelines.founder_customers.db import founder_check_sets as checks_db
from app.pipelines.founder_customers.db import founder_products as products_db
from app.pipelines.founder_customers.schemas.fit import FounderCheck, FounderChecksOut
from app.pipelines.founder_customers.schemas.founder import Customer, CustomerType
from app.pipelines.founder_customers.services import fit


async def checks_of(
    db: AsyncSession, *, user_id: UUID, product_id: UUID, works_with: list[str]
) -> FounderChecksOut:
    stored = await checks_db.get_checks(db, user_id=user_id, product_id=product_id)
    if stored is None:
        return FounderChecksOut(checks=fit.default_checks(works_with), saved=False)
    return FounderChecksOut(
        checks=[FounderCheck.model_validate(check) for check in stored], saved=True
    )


async def rate_run(
    db: AsyncSession, *, user_id: UUID, run: PipelineRun, customers: list[Customer]
) -> list[Customer]:
    """Each customer with its fit and checks, for the product as it is saved
    now. A search from before products had rows uses the run's own copy."""
    if not customers:
        return customers
    params = (run.params or {}).get("profile") or {}
    product_id: UUID | None = None
    intent = params
    with suppress(ValueError):
        product_id = UUID(run.subject or "")
    if product_id is not None and run.goal_id is not None:
        row = await products_db.get_product(
            db, user_id=user_id, goal_id=run.goal_id, product_id=product_id
        )
        if row is None:
            product_id = None
        else:
            intent = row.intent
    works_with = list((intent.get("product") or {}).get("works_with") or [])
    types = [CustomerType.model_validate(t) for t in intent.get("customer_types") or []]
    checks = (
        (await checks_of(db, user_id=user_id, product_id=product_id, works_with=works_with)).checks
        if product_id is not None
        else fit.default_checks(works_with)
    )
    return fit.annotate(
        customers, checks, types=types, works_with=works_with, today=datetime.now(UTC).date()
    )
