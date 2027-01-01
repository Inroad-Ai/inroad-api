"""Read my site: a run that asks inroad-sourcing to read the founder's own
website and keeps the suggested product rows. Reading never changes the saved
product. A read asked to go on to the first search fills it in first_search."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.goals import runs as goal_runs
from app.models.pipeline_run import PipelineRun
from app.pipelines.founder_customers.core.errors import FounderRunNotFound, FounderSearchFailed
from app.pipelines.founder_customers.db import founder_results as founder_results_db
from app.pipelines.founder_customers.schemas.product_read import (
    ProductReadResult,
    ProductReadRun,
    SourcingProductRead,
    SourcingProductReadRequest,
)
from app.pipelines.founder_customers.services.search_client import CustomerSearchClient

KIND = "founder_product_read"
# Sourcing's own deadline is 3 minutes; this leaves room for the queue.
WAIT_SECONDS = 300.0


async def start_read(
    db: AsyncSession,
    *,
    user_id: UUID,
    goal_id: UUID,
    product_id: UUID,
    website: str,
    then_search: bool = False,
) -> PipelineRun:
    """One read per product and website at a time: a second start returns the
    read in flight."""
    return await goal_runs.start_goal_run(
        db,
        user_id=user_id,
        goal_id=goal_id,
        kind=KIND,
        params={"website": website} | ({"then_search": True} if then_search else {}),
        subject=str(product_id),
    )


def website_of(run: PipelineRun) -> str:
    return str((run.params or {}).get("website", ""))


def wants_search(run: PipelineRun) -> bool:
    """Whether the first search should follow this read by itself."""
    return bool((run.params or {}).get("then_search"))


async def read_site(
    client: CustomerSearchClient, *, run_id: UUID, website: str
) -> ProductReadResult:
    """The run id is sourcing's idempotency key, so a retried job finds the
    same read instead of starting a second one."""
    read: SourcingProductRead = await client.submit_product_read(
        SourcingProductReadRequest(request_id=str(run_id), website=website)
    )
    if not read.is_terminal:
        read = await client.wait_for_product_read(read.id, timeout=WAIT_SECONDS)
    if read.status.value == "failed":
        error = read.error
        raise FounderSearchFailed(
            error.code if error else "unknown", error.message if error else ""
        )
    return ProductReadResult(product=read.product, pages=read.pages, notes=read.notes)


async def save_result(
    db: AsyncSession, *, user_id: UUID, run_id: UUID, result: ProductReadResult
) -> None:
    await founder_results_db.save_founder_result(
        db, user_id=user_id, pipeline_run_id=run_id, result=result.model_dump(mode="json")
    )


async def read_run(db: AsyncSession, *, user_id: UUID, run: PipelineRun) -> ProductReadRun:
    if run.kind != KIND:
        raise FounderRunNotFound()
    stored = await founder_results_db.get_founder_result(
        db, user_id=user_id, pipeline_run_id=run.id
    )
    result = ProductReadResult.model_validate(stored) if stored is not None else ProductReadResult()
    return ProductReadRun(
        **result.model_dump(),
        run_id=run.id,
        status=run.status,
        website=website_of(run),
        then_search=wants_search(run),
        error=run.error,
        error_code=run.error_code,
        created_at=run.created_at,
        finished_at=run.finished_at,
    )
