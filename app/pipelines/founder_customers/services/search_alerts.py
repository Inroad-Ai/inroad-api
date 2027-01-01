"""The in-app notice for a founder who asked to be told when a later search
finds a new company."""

from __future__ import annotations

from collections.abc import Sequence
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.pipeline_run import PipelineRun
from app.pipelines.founder_customers.db import founder_search_settings as settings_db
from app.pipelines.founder_customers.schemas.founder import FounderResultBody
from app.pipelines.founder_customers.services import left_out
from app.pipelines.founder_customers.services.outreach_contacts import customer_key
from app.pipelines.founder_customers.services.search_history import FinishedSearch

# Company names a notice keeps; the count says how many there were.
NAMES_KEPT = 5


async def is_watching(db: AsyncSession, *, user_id: UUID, product_id: UUID) -> bool:
    setting = await settings_db.get_setting(db, user_id=user_id, product_id=product_id)
    return setting is not None and setting.watching


async def record(
    db: AsyncSession,
    *,
    user_id: UUID,
    run: PipelineRun,
    result: FounderResultBody,
    earlier: Sequence[FinishedSearch],
) -> None:
    """`earlier` are the product's other finished searches. A company any of
    them had, or one the founder left out, is not news."""
    known = {customer_key(c) for search in earlier for c in search.result.decided()}
    gone = {left.name.casefold() for left in await left_out.of_run(db, user_id=user_id, run=run)}
    new = [
        c
        for c in sorted(result.decided(), key=lambda c: c.rank)
        if customer_key(c) not in known and c.name.casefold() not in gone
    ]
    if not new or run.goal_id is None or not run.subject:
        return
    await settings_db.add_alert(
        db,
        user_id=user_id,
        goal_id=run.goal_id,
        product_id=UUID(run.subject),
        run_id=run.id,
        found=len(new),
        names=[c.name for c in new[:NAMES_KEPT]],
    )
