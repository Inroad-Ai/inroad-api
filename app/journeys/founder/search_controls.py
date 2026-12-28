"""What the founder can do to a search beyond starting it: stop it, start one
from a company they would love to have, pick how often it runs again, and ask
to be told about new companies."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.core.rate_limit import enforce
from app.core.rate_limit_policies import FOUNDER_RUN_PER_USER
from app.db import pipeline_run as pipeline_run_db
from app.db import users as users_db
from app.goals import runs as goal_runs
from app.journeys.founder import service
from app.journeys.founder.schemas import FounderIntent
from app.models.pipeline_run import PipelineRun
from app.pipelines.founder_customers.core.errors import (
    FounderProductIncomplete,
    FounderRunNotFound,
)
from app.pipelines.founder_customers.db import founder_products as products_db
from app.pipelines.founder_customers.db import founder_search_settings as settings_db
from app.pipelines.founder_customers.schemas.founder import FounderProfile, FounderRun
from app.pipelines.founder_customers.schemas.search_controls import (
    FounderAlertList,
    FounderAlertOut,
    SearchSettingsIn,
    SearchSettingsOut,
)
from app.pipelines.founder_customers.services import founder_runs, search_stop

logger = logging.getLogger(__name__)

INTERVALS = {"daily": timedelta(days=1), "weekly": timedelta(days=7)}
# Nobody who stopped using Inroad keeps having searches paid for.
ACTIVE_WITHIN = timedelta(days=14)
MAX_ALERTS = 50
# Sourcing reads no more of a customer type's description than this.
_MAX_DESCRIPTION = 4000

SEARCH_RUNNING = AppError(
    "search_running",
    "A search is already running. Try again when it ends, or stop it first.",
    status_code=409,
)


async def stop_search(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, product_id: UUID, run_id: UUID
) -> FounderRun:
    """Stopping a search that already ended changes nothing."""
    await service.get_product(db, user_id=user_id, goal_id=goal_id, product_id=product_id)
    run = await goal_runs.get_goal_run(db, user_id=user_id, goal_id=goal_id, run_id=run_id)
    if run.kind != founder_runs.KIND or run.subject != str(product_id):
        raise FounderRunNotFound()
    await search_stop.stop(db, user_id=user_id, run_id=run.id)
    await db.refresh(run)
    return await founder_runs.read_run(db, user_id=user_id, run=run)


def like_company(profile: FounderProfile, company: str) -> FounderProfile:
    """Sourcing has no field for an example company, so it goes first in each
    customer type's description, which its planning and matching read."""
    lead = f"The founder would love a customer like {company}. Look for similar ones."
    types = [
        t.model_copy(update={"description": f"{lead} {t.description}"[:_MAX_DESCRIPTION]})
        for t in profile.customer_types
    ]
    return profile.model_copy(update={"customer_types": types})


async def start_like(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, product_id: UUID, company: str
) -> PipelineRun:
    product = await service.get_product(db, user_id=user_id, goal_id=goal_id, product_id=product_id)
    intent = FounderIntent.model_validate(product.intent)
    missing = intent.missing()
    if missing:
        raise FounderProductIncomplete(missing)
    # A running search would be handed back and the example silently dropped.
    active = await pipeline_run_db.find_active_run(
        db, user_id=user_id, goal_id=goal_id, kind=founder_runs.KIND, subject=str(product_id)
    )
    if active is not None:
        raise SEARCH_RUNNING
    return await founder_runs.start_run(
        db,
        user_id=user_id,
        goal_id=goal_id,
        product_id=product.id,
        profile=like_company(intent.to_profile(), company),
    )


async def get_settings(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, product_id: UUID
) -> SearchSettingsOut:
    await service.get_product(db, user_id=user_id, goal_id=goal_id, product_id=product_id)
    setting = await settings_db.get_setting(db, user_id=user_id, product_id=product_id)
    if setting is None:
        return SearchSettingsOut()
    return SearchSettingsOut(
        frequency=setting.frequency,
        next_run_at=setting.next_run_at,
        watching=setting.watching,
    )


async def save_settings(
    db: AsyncSession,
    *,
    user_id: UUID,
    goal_id: UUID,
    product_id: UUID,
    body: SearchSettingsIn,
    now: datetime | None = None,
) -> SearchSettingsOut:
    """Asking to be told while searches are off turns on a weekly one: without
    a later search there is nothing to tell."""
    current = await get_settings(db, user_id=user_id, goal_id=goal_id, product_id=product_id)
    watching = current.watching if body.watching is None else body.watching
    frequency = body.frequency or current.frequency
    if body.watching and body.frequency is None and frequency == "off":
        frequency = "weekly"
    if frequency == "off":
        next_run_at = None
    elif frequency != current.frequency or current.next_run_at is None:
        next_run_at = (now or datetime.now(UTC)) + INTERVALS[frequency]
    else:
        next_run_at = current.next_run_at
    await settings_db.save_setting(
        db,
        user_id=user_id,
        goal_id=goal_id,
        product_id=product_id,
        values={"frequency": frequency, "next_run_at": next_run_at, "watching": watching},
    )
    return SearchSettingsOut(frequency=frequency, next_run_at=next_run_at, watching=watching)


async def list_alerts(db: AsyncSession, *, user_id: UUID, goal_id: UUID) -> FounderAlertList:
    await service.list_products(db, user_id=user_id, goal_id=goal_id)
    products = await products_db.list_products(db, user_id=user_id, goal_id=goal_id)
    names = {p.id: ((p.intent or {}).get("product") or {}).get("name") for p in products}
    alerts = await settings_db.list_alerts(db, user_id=user_id, goal_id=goal_id, limit=MAX_ALERTS)
    return FounderAlertList(
        items=[
            FounderAlertOut(
                id=a.id,
                product_id=a.product_id,
                product_name=names.get(a.product_id) or "Your product",
                run_id=a.run_id,
                found=a.found,
                names=a.names,
                created_at=a.created_at,
            )
            for a in alerts
        ]
    )


async def run_due(db: AsyncSession, *, now: datetime | None = None) -> int:
    """Starts the searches whose time has come. Returns how many started. The
    same hourly limit and one-search-per-product rule as the button apply."""
    now = now or datetime.now(UTC)
    due = [
        (s.user_id, s.goal_id, s.product_id, s.frequency)
        for s in await settings_db.list_due(db, now=now)
    ]
    if not due:
        return 0
    active = await users_db.users_signed_in_since(db, since=now - ACTIVE_WITHIN)
    started = 0
    for user_id, goal_id, product_id, frequency in due:
        # Moved on first: a crash halfway must not run the same search again and again.
        await settings_db.save_setting(
            db,
            user_id=user_id,
            goal_id=goal_id,
            product_id=product_id,
            values={"next_run_at": now + INTERVALS[frequency]},
        )
        if user_id not in active:
            continue
        try:
            await enforce(FOUNDER_RUN_PER_USER, str(user_id))
            await service.start_run(db, user_id=user_id, goal_id=goal_id, product_id=product_id)
        except AppError as exc:  # paused goal, unfinished product, hourly limit
            logger.info("scheduled founder search not started: %s", exc.code)
            continue
        except Exception:
            await db.rollback()
            logger.exception("scheduled founder search failed to start")
            continue
        started += 1
    return started
