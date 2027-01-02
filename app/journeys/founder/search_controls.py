"""What the founder can do to a search beyond starting it: stop it, start one
from a company they would love to have, pick how often it runs again, and ask
to be told about new companies."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.billing import credits
from app.core.errors import AppError
from app.core.rate_limit import enforce
from app.core.rate_limit_policies import FOUNDER_RUN_PER_USER
from app.db import pipeline_run as pipeline_run_db
from app.db import users as users_db
from app.goals import runs as goal_runs
from app.journeys.founder import service
from app.journeys.founder.emails import local
from app.journeys.founder.schemas import FounderIntent
from app.models.pipeline_run import PipelineRun
from app.pipelines.founder_customers.core.errors import (
    FounderProductIncomplete,
    FounderRunNotFound,
    FounderSearchRunning,
)
from app.pipelines.founder_customers.db import founder_products as products_db
from app.pipelines.founder_customers.db import founder_search_settings as settings_db
from app.pipelines.founder_customers.schemas.founder import FounderProfile, FounderRun, SearchTask
from app.pipelines.founder_customers.schemas.search_controls import (
    FounderAlertList,
    FounderAlertOut,
    SearchSettingsIn,
    SearchSettingsOut,
)
from app.pipelines.founder_customers.services import founder_runs, search_ask, search_stop

logger = logging.getLogger(__name__)

INTERVALS = {"daily": timedelta(days=1), "weekly": timedelta(days=7)}
DEFAULT_HOUR = 8
WEEKDAYS = [0, 1, 2, 3, 4]
# Nobody who stopped using IntroLee keeps having searches paid for.
ACTIVE_WITHIN = timedelta(days=14)
IDLE_WEEK = timedelta(days=7)
MONDAY = 0
# How long after the first look the second one on a Monday starts: 08:00 and 14:00.
MONDAY_GAP_HOURS = 6
MAX_ALERTS = 50
# Sourcing reads no more of a customer type's description than this.
_MAX_DESCRIPTION = 4000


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
        raise FounderSearchRunning()
    return await founder_runs.start_run(
        db,
        user_id=user_id,
        goal_id=goal_id,
        product_id=product.id,
        profile=like_company(intent.to_profile(), company),
    )


async def find_more(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, product_id: UUID, task: SearchTask
) -> PipelineRun:
    """A search for one thing, built from the product's whole list as it reads now."""
    product = await service.get_product(db, user_id=user_id, goal_id=goal_id, product_id=product_id)
    intent = FounderIntent.model_validate(product.intent)
    missing = intent.missing()
    if missing:
        raise FounderProductIncomplete(missing)
    view = await service.get_latest_run(db, user_id=user_id, goal_id=goal_id, product_id=product_id)
    return await founder_runs.start_run(
        db,
        user_id=user_id,
        goal_id=goal_id,
        product_id=product.id,
        profile=intent.to_profile(),
        ask=search_ask.ask_for(task, view),
    )


def next_run(
    frequency: str,
    *,
    hour: int | None,
    days: list[int] | None,
    zone: str | None,
    now: datetime,
    monday_twice: bool = False,
) -> datetime:
    """A day or a week from now, unless a time was picked: then the next picked
    day at that hour in the founder's own time, and for weekly about a week on.
    `monday_twice` adds a later look on Mondays to a daily search, unless that
    would fall on the next day."""
    if hour is None:
        return now + INTERVALS[frequency]
    here = local(now, zone or "UTC")
    earliest = here if frequency == "daily" else here + timedelta(days=6)
    allowed = days or WEEKDAYS
    for offset in range(8):
        day = earliest.date() + timedelta(days=offset)
        if day.weekday() not in allowed:
            continue
        hours = [hour]
        if monday_twice and frequency == "daily" and day.weekday() == MONDAY:
            hours += [h for h in [hour + MONDAY_GAP_HOURS] if h < 24]
        for each in hours:
            at = datetime(day.year, day.month, day.day, each, tzinfo=here.tzinfo)
            if at > earliest:
                return at.astimezone(UTC)
    return now + INTERVALS[frequency]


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
        hour=setting.run_hour,
        days=setting.run_days or [],
        timezone=setting.run_zone,
        daily_limit=setting.daily_limit,
        pause_when_idle=setting.pause_when_idle,
        monday_twice=setting.monday_twice,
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
    hour = current.hour if body.hour is None else body.hour
    days = sorted(set(body.days)) if body.days else current.days
    zone = body.timezone or current.timezone
    # Null is an answer here (no limit), so only a field left out keeps the old one.
    sent_limit = "daily_limit" in body.model_fields_set
    daily_limit = body.daily_limit if sent_limit else current.daily_limit
    idle = current.pause_when_idle if body.pause_when_idle is None else body.pause_when_idle
    twice = current.monday_twice if body.monday_twice is None else body.monday_twice
    if (body.days or body.monday_twice) and hour is None:
        hour = DEFAULT_HOUR
    if hour is not None and not days:
        days = WEEKDAYS
    moved = (hour, days, zone, twice) != (
        current.hour,
        current.days,
        current.timezone,
        current.monday_twice,
    )
    if frequency == "off":
        next_run_at = None
    elif frequency != current.frequency or current.next_run_at is None or moved:
        next_run_at = next_run(
            frequency,
            hour=hour,
            days=days,
            zone=zone,
            now=now or datetime.now(UTC),
            monday_twice=twice,
        )
    else:
        next_run_at = current.next_run_at
    await settings_db.save_setting(
        db,
        user_id=user_id,
        goal_id=goal_id,
        product_id=product_id,
        values={
            "frequency": frequency,
            "next_run_at": next_run_at,
            "watching": watching,
            "run_hour": hour,
            "run_days": days or None,
            "run_zone": zone,
            "daily_limit": daily_limit,
            "pause_when_idle": idle,
            "monday_twice": twice,
        },
    )
    return SearchSettingsOut(
        frequency=frequency,
        next_run_at=next_run_at,
        watching=watching,
        hour=hour,
        days=days,
        timezone=zone,
        daily_limit=daily_limit,
        pause_when_idle=idle,
        monday_twice=twice,
    )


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


@dataclass(frozen=True)
class _Due:
    """A due setting's values, read before the first commit expires the row."""

    user_id: UUID
    goal_id: UUID
    product_id: UUID
    following: datetime
    zone: str | None
    daily_limit: int | None
    pause_when_idle: bool


async def _left_today(db: AsyncSession, due: _Due, *, now: datetime) -> int | None:
    """How many more companies the founder's own day has room for. None: no limit."""
    if due.daily_limit is None:
        return None
    midnight = local(now, due.zone or "UTC").replace(hour=0, minute=0, second=0, microsecond=0)
    found = await founder_runs.found_between(
        db, user_id=due.user_id, product_id=due.product_id, since=midnight, until=now
    )
    return max(0, due.daily_limit - found)


async def run_due(db: AsyncSession, *, now: datetime | None = None) -> int:
    """Starts the searches whose time has come. Returns how many started. The
    same hourly limit and one-search-per-product rule as the button apply."""
    now = now or datetime.now(UTC)
    due = [
        _Due(
            user_id=s.user_id,
            goal_id=s.goal_id,
            product_id=s.product_id,
            following=next_run(
                s.frequency,
                hour=s.run_hour,
                days=s.run_days,
                zone=s.run_zone,
                now=now,
                monday_twice=s.monday_twice,
            ),
            zone=s.run_zone,
            daily_limit=s.daily_limit,
            pause_when_idle=s.pause_when_idle,
        )
        for s in await settings_db.list_due(db, now=now)
    ]
    if not due:
        return 0
    active = await users_db.users_signed_in_since(db, since=now - ACTIVE_WITHIN)
    allowed = await credits.may_work_automatically(db, [item.user_id for item in due])
    this_week = await users_db.users_signed_in_since(db, since=now - IDLE_WEEK)
    started = 0
    for item in due:
        ids = {"user_id": item.user_id, "goal_id": item.goal_id, "product_id": item.product_id}
        # Moved on first: a crash halfway must not run the same search again and again.
        await settings_db.save_setting(db, **ids, values={"next_run_at": item.following})
        if item.user_id not in (this_week if item.pause_when_idle else active):
            continue
        if item.user_id not in allowed:
            continue
        try:
            room = await _left_today(db, item, now=now)
            if room == 0:
                continue
            await enforce(FOUNDER_RUN_PER_USER, str(item.user_id))
            await service.start_run(db, **ids, limit=room)
        except AppError as exc:  # paused goal, unfinished product, hourly limit
            logger.info("scheduled founder search not started: %s", exc.code)
            continue
        except Exception:
            await db.rollback()
            logger.exception("scheduled founder search failed to start")
            continue
        started += 1
    return started
