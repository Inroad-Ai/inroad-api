from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.db import pipeline_run as pipeline_run_db
from app.goals import runs as goal_runs
from app.models.pipeline_run import PipelineRun
from app.pipelines.founder_customers.core.errors import FounderRunNotFound, FounderSearchRunning
from app.pipelines.founder_customers.db import founder_results as founder_results_db
from app.pipelines.founder_customers.schemas.founder import (
    FounderProfile,
    FounderResultBody,
    FounderRun,
    FounderRunProduct,
)
from app.pipelines.founder_customers.schemas.sourcing import SourcingAlreadyFound, SourcingAsk
from app.pipelines.founder_customers.services import (
    founder_checks,
    founder_progress,
    left_out,
    live_customers,
    outreach_contacts,
    search_alerts,
    search_ask,
    search_history,
    search_stop,
    write_ahead,
)
from app.pipelines.founder_customers.services.search_history import FinishedSearch

logger = logging.getLogger(__name__)

KIND = "founder_customers"
# The most searches of one product read together.
MAX_SEARCHES = 50


async def start_run(
    db: AsyncSession,
    *,
    user_id: UUID,
    goal_id: UUID,
    product_id: UUID,
    profile: FounderProfile,
    limit: int | None = None,
    ask: SourcingAsk | None = None,
) -> PipelineRun:
    """One search per product at a time: a second start returns the run in
    flight, even if the product was edited since, unless either of the two was
    `ask`ed for one thing only: that is not the search they meant. The run keeps its own copy of
    the product, so a later edit never changes what a search was for. With a
    `limit` the run keeps only that many of the best companies."""
    subject = str(product_id)
    active = await pipeline_run_db.find_active_run(
        db, user_id=user_id, goal_id=goal_id, kind=KIND, subject=subject
    )
    if active is not None:
        if ask is not None or search_ask.stored(active.params).task != "all":
            raise FounderSearchRunning()
        return active
    return await goal_runs.start_goal_run(
        db,
        user_id=user_id,
        goal_id=goal_id,
        kind=KIND,
        params={"profile": profile.model_dump(mode="json")}
        | ({} if limit is None else {"limit": limit})
        | ({} if ask is None else search_ask.to_params(ask)),
        subject=subject,
    )


def _profile_of(run: PipelineRun) -> FounderProfile:
    return FounderProfile.model_validate((run.params or {})["profile"])


async def load_profile(db: AsyncSession, *, user_id: UUID, run_id: UUID) -> FounderProfile:
    run = await pipeline_run_db.get_pipeline_run(db, user_id=user_id, run_id=run_id)
    if run is None or run.kind != KIND:
        raise FounderRunNotFound()
    return _profile_of(run)


async def load_limit(db: AsyncSession, *, user_id: UUID, run_id: UUID) -> int | None:
    """The most companies this run may keep. None: no limit."""
    run = await pipeline_run_db.get_pipeline_run(db, user_id=user_id, run_id=run_id)
    limit = (run.params or {}).get("limit") if run is not None else None
    return limit if isinstance(limit, int) else None


async def found_between(
    db: AsyncSession, *, user_id: UUID, product_id: UUID, since: datetime, until: datetime
) -> int:
    """How many companies the product's searches that finished in this time found."""
    runs = await pipeline_run_db.list_finished_runs(
        db,
        user_id=user_id,
        kind=KIND,
        subject=str(product_id),
        until=until,
        limit=MAX_SEARCHES,
    )
    stored = await founder_results_db.get_founder_results(
        db,
        user_id=user_id,
        pipeline_run_ids=[r.id for r in runs if r.finished_at and r.finished_at >= since],
    )
    return sum(len(FounderResultBody.model_validate(body).decided()) for body in stored.values())


async def finished_searches(
    db: AsyncSession, *, user_id: UUID, run: PipelineRun
) -> list[FinishedSearch]:
    """The product's searches that had finished when `run` ended (all of them
    while it runs), the last finished first; `run` itself once its result is saved."""
    runs = await pipeline_run_db.list_finished_runs(
        db,
        user_id=user_id,
        kind=KIND,
        subject=run.subject or "",
        until=run.finished_at or datetime.now(UTC),
        limit=MAX_SEARCHES,
    )
    if run.id not in {r.id for r in runs}:
        # A result saved a moment before its run is marked completed still counts.
        runs = [run, *runs]
    stored = await founder_results_db.get_founder_results(
        db, user_id=user_id, pipeline_run_ids=[r.id for r in runs]
    )
    return [
        search_history.of_run(r, FounderResultBody.model_validate(stored[r.id]))
        for r in runs
        if r.id in stored
    ]


async def already_found(db: AsyncSession, *, user_id: UUID, run_id: UUID) -> SourcingAlreadyFound:
    """What the product's earlier searches found, for a new search to skip."""
    run = await pipeline_run_db.get_pipeline_run(db, user_id=user_id, run_id=run_id)
    if run is None or run.kind != KIND:
        raise FounderRunNotFound()
    earlier = [
        s for s in await finished_searches(db, user_id=user_id, run=run) if s.run_id != run_id
    ]
    return search_history.already_found(earlier)


async def _live_search(run: PipelineRun, finished: list[FinishedSearch]) -> FinishedSearch | None:
    """What a running search has found so far, as the newest search.
    None once its result is saved, and for a run that ended without one."""
    if run.status not in ("pending", "running") or run.id in {s.run_id for s in finished}:
        return None
    try:
        found = await live_customers.load_all(run.id)
    except Exception:  # noqa: BLE001 - a view only; the run reads without it
        logger.warning("founder live customers not readable", exc_info=True)
        return None
    return search_history.of_run(run, found) if found is not None else None


async def read_run(db: AsyncSession, *, user_id: UUID, run: PipelineRun) -> FounderRun:
    """The run's status and its own counts and notes, with the customers,
    competitors and investors of every finished search up to it. A search
    still running also shows the customers it found so far, first; one that
    failed keeps showing only what came before."""
    if run.kind != KIND:
        raise FounderRunNotFound()
    stored = await founder_results_db.get_founder_result(
        db, user_id=user_id, pipeline_run_id=run.id
    )
    result = FounderResultBody.model_validate(stored) if stored is not None else FounderResultBody()
    finished = await finished_searches(db, user_id=user_id, run=run)
    live = await _live_search(run, finished)
    combined = search_history.combine(finished if live is None else [live, *finished])
    not_a_fit = await left_out.of_run(db, user_id=user_id, run=run)
    rated = await founder_checks.rate_run(
        db, user_id=user_id, run=run, customers=combined.customers
    )
    task = search_ask.stored(run.params).task
    new_investors = sum(i.found_in == [run.id] for i in combined.investors)
    gone = {left.name.casefold() for left in not_a_fit}
    result = result.model_copy(
        update={
            # Filtered after numbering, so the other companies keep their numbers.
            "customers": [c for c in rated if c.name.casefold() not in gone],
            "competitors": combined.competitors,
            "investors": combined.investors,
            "notes": search_ask.notes_for(task, result, new_investors=new_investors),
        }
    )
    progress: list[dict[str, Any]] = []
    if run.status in ("pending", "running"):
        try:
            progress = await founder_progress.load(run.id)
        except Exception:  # noqa: BLE001 - progress is a view; the run reads without it
            logger.warning("founder search progress not readable", exc_info=True)
    return FounderRun(
        **result.model_dump(),
        run_id=run.id,
        status=run.status,
        error=run.error,
        error_code=run.error_code,
        created_at=run.created_at,
        finished_at=run.finished_at,
        product=FounderRunProduct(name=_profile_of(run).product.name),
        task=task,
        progress=progress,
        searches=[s for s in combined.searches if live is None or s.run_id != run.id],
        left_out=not_a_fit,
    )


async def save_result(
    db: AsyncSession, *, user_id: UUID, run_id: UUID, result: FounderResultBody
) -> None:
    if await search_stop.is_stopped(db, run_id):
        # What was found when the founder stopped is already saved.
        return
    await founder_results_db.save_founder_result(
        db, user_id=user_id, pipeline_run_id=run_id, result=result.model_dump(mode="json")
    )
    try:
        await _refresh_contacts(db, user_id=user_id, run_id=run_id, result=result)
    except Exception:  # noqa: BLE001 - the result is saved; the next Write click refreshes too
        await db.rollback()
        logger.warning("founder contacts not refreshed for run %s", run_id, exc_info=True)
    try:
        await _tell_watcher(db, user_id=user_id, run_id=run_id, result=result)
    except Exception:  # noqa: BLE001 - a missed notice must not fail a saved search
        await db.rollback()
        logger.warning("founder alert not written for run %s", run_id, exc_info=True)
    await write_ahead.queue(run_id, user_id)


async def _tell_watcher(
    db: AsyncSession, *, user_id: UUID, run_id: UUID, result: FounderResultBody
) -> None:
    run = await pipeline_run_db.get_pipeline_run(db, user_id=user_id, run_id=run_id)
    if run is None or run.kind != KIND or not run.subject:
        return
    if not await search_alerts.is_watching(db, user_id=user_id, product_id=UUID(run.subject)):
        return
    finished = await finished_searches(db, user_id=user_id, run=run)
    earlier = [s for s in finished if s.run_id != run_id]
    await search_alerts.record(db, user_id=user_id, run=run, result=result, earlier=earlier)


async def _refresh_contacts(
    db: AsyncSession, *, user_id: UUID, run_id: UUID, result: FounderResultBody
) -> None:
    """Contacts started while this search ran take the customer as the saved
    list reads it, with the buyer and email found after the first read."""
    if not result.customers:
        return
    run = await pipeline_run_db.get_pipeline_run(db, user_id=user_id, run_id=run_id)
    if run is None or run.kind != KIND or run.goal_id is None or not run.subject:
        return
    view = await read_run(db, user_id=user_id, run=run)
    found = {outreach_contacts.customer_key(c) for c in result.customers}
    await outreach_contacts.refresh_saved(
        db,
        user_id=user_id,
        goal_id=run.goal_id,
        product_id=UUID(run.subject),
        customers=[c for c in view.customers if outreach_contacts.customer_key(c) in found],
        competitors=view.competitors,
    )
