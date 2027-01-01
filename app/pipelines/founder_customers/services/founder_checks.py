"""A product's checks, and rating a run's customers against them."""

from __future__ import annotations

from collections import Counter
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.pipeline_run import PipelineRun
from app.pipelines.founder_customers.db import founder_check_sets as checks_db
from app.pipelines.founder_customers.db import founder_products as products_db
from app.pipelines.founder_customers.schemas.fit import (
    CheckPreview,
    ChecksPreview,
    CheckTally,
    FounderCheck,
    FounderChecksOut,
)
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


@dataclass(frozen=True)
class Basis:
    """What customers are rated against."""

    checks: list[FounderCheck]
    types: list[CustomerType]
    works_with: list[str]


async def basis_of_run(db: AsyncSession, *, user_id: UUID, run: PipelineRun) -> Basis:
    """The product as it is saved now. A search from before products had rows
    uses the run's own copy."""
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
    return Basis(checks=checks, types=types, works_with=works_with)


async def rate_run(
    db: AsyncSession, *, user_id: UUID, run: PipelineRun, customers: list[Customer]
) -> list[Customer]:
    """Each customer with its fit and checks."""
    if not customers:
        return customers
    basis = await basis_of_run(db, user_id=user_id, run=run)
    return fit.annotate(
        customers,
        basis.checks,
        types=basis.types,
        works_with=basis.works_with,
        today=datetime.now(UTC).date(),
    )


def preview(
    customers: list[Customer],
    checks: list[FounderCheck],
    *,
    types: list[CustomerType],
    works_with: list[str],
) -> ChecksPreview:
    """`customers` as a run reads them, with the rating they have now."""
    tried = fit.annotate(
        [c for c in customers if c.checked and not c.checking],
        checks,
        types=types,
        works_with=works_with,
        today=datetime.now(UTC).date(),
    )
    now = {c.rank: c.fit.rating for c in customers if c.fit}
    rated = sorted((c for c in tried if c.fit), key=lambda c: (-c.fit.score, c.rank))
    companies = [
        CheckPreview(
            rank=c.rank,
            name=c.name,
            url=c.url,
            before=now.get(c.rank, c.fit.rating),
            after=c.fit.rating,
            fails=[result.label for result in c.checks if result.result == "fail"],
        )
        for c in rated
    ]
    given = Counter((result.id, result.result) for c in tried for result in c.checks)
    return ChecksPreview(
        companies=companies,
        checks=[
            CheckTally(
                id=check.id,
                passes=given[check.id, "pass"],
                fails=given[check.id, "fail"],
                unknown=given[check.id, "unknown"],
            )
            for check in checks
        ],
    )
