"""Any industry a person types: one we have opens now; a new one is defined
and built by inroad-sourcing, and copied here the moment it is published."""

from __future__ import annotations

import logging
import re
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.arq_pool import get_arq_pool
from app.core.rate_limit import enforce
from app.core.rate_limit_policies import EXPLORE_INDUSTRY_REQUEST_PER_USER
from app.core.settings import settings
from app.pipelines.industry_explore.db import industries as industries_db
from app.pipelines.industry_explore.db import requests as requests_db
from app.pipelines.industry_explore.jobs.copy_industries import JOB_ID as COPY_JOB_ID
from app.pipelines.industry_explore.models.industry import Industry
from app.pipelines.industry_explore.models.industry_request import IndustryRequest
from app.pipelines.industry_explore.schemas.explore import (
    ExploreSearch,
    ExploreSearchList,
    IndustryAskOut,
)
from app.pipelines.industry_explore.schemas.sourcing import IndustryProgress
from app.pipelines.industry_explore.services import copy
from app.pipelines.industry_explore.services.industry_client import IndustryClient
from app.services.sourcing_client import SourcingError, SourcingNotConfigured

logger = logging.getLogger(__name__)

# New industries one person may start. Asking for one we have never counts.
MAX_NEW_PER_USER = 3
MIN_WORDS, MAX_WORDS = 2, 80


_PLACE = re.compile(r"^[a-z][a-z .,'-]{1,39}$")
ANYWHERE = frozenset({"anywhere", "worldwide", "global", "any"})
HISTORY_SIZE = 30
# Sourcing requeues a failed build when it is asked for it again. The web asks
# every few seconds while a build runs, so each person's request is sent again
# at most this often and this many times.
RETRY_WAIT = timedelta(minutes=30)
MAX_RETRIES = 2


def clean_place(text: str | None) -> str | None:
    """A country or region, capitalised; None for anywhere or a non-place."""
    place = " ".join((text or "").split())
    if not place or place.lower() in ANYWHERE or not _PLACE.match(place.lower()):
        return None
    return " ".join(w[:1].upper() + w[1:] for w in place.split(" "))


def asked_key(words: str) -> str | None:
    key = " ".join(words.lower().split())
    if not (MIN_WORDS <= len(key) <= MAX_WORDS) or not any(c.isalpha() for c in key):
        return None
    return key


async def _copy_soon() -> None:
    """Copy what sourcing just published, at most once a minute, instead of
    waiting for the copy cron. A queue failure only delays it to the cron."""
    minute = datetime.now(UTC).strftime("%Y%m%d%H%M")
    try:
        await get_arq_pool().enqueue_job("copy_industries", _job_id=f"{COPY_JOB_ID}:{minute}")
    except Exception:  # noqa: BLE001 - the cron copies it later
        logger.warning("explore copy could not be queued")


async def _copy_now(db: AsyncSession, slug: str, client: IndustryClient) -> Industry | None:
    """Copies the one industry this person waits for, so it opens on this ask
    instead of after a copy of every industry. None leaves it to the queue."""
    if not settings.explore_copy_enabled:
        return None
    try:
        await copy.copy_one(db, client, slug)
    except (SourcingError, SQLAlchemyError) as exc:
        logger.warning(
            "explore copy of one industry failed",
            extra={"extra_fields": {"industry": slug, "reason": type(exc).__name__}},
        )
        return None
    return await industries_db.industry(db, slug)


def _ready(slug: str, here: Industry) -> IndustryAskOut:
    return IndustryAskOut(
        state="ready", slug=slug, name=here.name, companies=here.counts.get("companies")
    )


async def state(db: AsyncSession, slug: str, client: IndustryClient) -> IndustryAskOut:
    here = await industries_db.industry(db, slug)
    if here is not None:
        return _ready(slug, here)
    status = await client.industry_status(slug)
    if status.state == "published":
        here = await _copy_now(db, slug, client)
        if here is not None:
            return _ready(slug, here)
        await _copy_soon()
        return IndustryAskOut(
            state="building",
            slug=slug,
            name=status.name,
            companies=status.companies,
            progress=IndustryProgress(step="copy", companies=status.companies),
        )
    if status.state == "unknown":
        return IndustryAskOut(state="not_an_industry", slug=slug)
    return IndustryAskOut(
        state=status.state,
        slug=slug,
        name=status.name,
        companies=status.companies,
        progress=status.progress,
        preview=status.preview,
    )


async def _rebuild(
    db: AsyncSession,
    *,
    request: IndustryRequest,
    key: str,
    place: str | None,
    client: IndustryClient,
    failed: IndustryAskOut,
) -> IndustryAskOut:
    """Asks sourcing for a failed build again, so it requeues it. Its status
    says failed until the new build starts, so a recent retry shows as building."""
    building = IndustryAskOut(state="building", slug=request.slug, name=failed.name)
    if request.retried_at is not None and datetime.now(UTC) - request.retried_at < RETRY_WAIT:
        return building
    if request.retries >= MAX_RETRIES:
        return failed
    await enforce(EXPLORE_INDUSTRY_REQUEST_PER_USER, str(request.user_id))
    found = await client.request_industry(key, allow_new=False, location=place)
    if found.status != "existing" or found.slug != request.slug:
        return failed
    await requests_db.mark_retried(db, user_id=request.user_id, asked=request.asked)
    return building


async def ask(
    db: AsyncSession,
    *,
    user_id: UUID,
    words: str,
    client: IndustryClient,
    location: str | None = None,
) -> IndustryAskOut:
    key = asked_key(words)
    if key is None:
        return IndustryAskOut(state="not_an_industry")
    place = clean_place(location)
    asked = f"{key} in {place.lower()}" if place else key
    earlier = await requests_db.get(db, user_id=user_id, asked=asked)
    if earlier is not None:
        await requests_db.touch(db, user_id=user_id, asked=asked)
        try:
            now = await state(db, earlier.slug, client)
            if now.state != "failed":
                return now
            return await _rebuild(
                db, request=earlier, key=key, place=place, client=client, failed=now
            )
        except SourcingError:
            return IndustryAskOut(state="unavailable", slug=earlier.slug)
    room = await requests_db.count_created(db, user_id=user_id) < MAX_NEW_PER_USER
    await enforce(EXPLORE_INDUSTRY_REQUEST_PER_USER, str(user_id))
    try:
        found = await client.request_industry(key, allow_new=room, location=place)
    except SourcingError:
        return IndustryAskOut(state="unavailable")
    if found.status == "not_found":
        return IndustryAskOut(state="user_limit")
    if found.status in ("not_an_industry", "daily_limit", "unavailable"):
        return IndustryAskOut(state=found.status)
    if found.slug is None:
        return IndustryAskOut(state="unavailable")
    # Sourcing drops a place it cannot use and builds worldwide; the history
    # must not name a country the industry does not have.
    local = place and (found.name or "").casefold().endswith(f" in {place.casefold()}")
    await requests_db.record(
        db,
        user_id=user_id,
        asked=asked,
        slug=found.slug,
        outcome=found.status,
        words=" ".join(words.split()),
        location=place if local else None,
    )
    try:
        now = await state(db, found.slug, client)
    except SourcingError:
        return IndustryAskOut(state="building", slug=found.slug, name=found.name)
    if now.state == "failed" and found.status == "existing":
        # Asking for an industry it has requeues a failed build there.
        await requests_db.mark_retried(db, user_id=user_id, asked=asked)
        return IndustryAskOut(state="building", slug=found.slug, name=now.name)
    return now


async def history(db: AsyncSession, *, user_id: UUID) -> ExploreSearchList:
    rows = await requests_db.history(db, user_id=user_id, limit=HISTORY_SIZE)
    ready = {i.slug: i.name for i in await industries_db.all_industries(db)}
    searches = []
    for row in rows:
        words = row.words or row.asked.split(" in ")[0]
        searches.append(
            ExploreSearch(
                id=row.id,
                words=words,
                location=row.location,
                slug=row.slug,
                name=ready.get(row.slug)
                or (f"{words} in {row.location}" if row.location else words),
                ready=row.slug in ready,
                searched_at=row.last_asked_at,
            )
        )
    return ExploreSearchList(searches=searches)


async def hide_search(db: AsyncSession, *, user_id: UUID, search_id: UUID) -> bool:
    return await requests_db.hide(db, user_id=user_id, request_id=search_id)


async def ask_sourcing(
    db: AsyncSession, *, user_id: UUID, words: str, location: str | None = None
) -> IndustryAskOut:
    try:
        client = IndustryClient.from_settings()
    except SourcingNotConfigured:
        return IndustryAskOut(state="unavailable")
    try:
        return await ask(db, user_id=user_id, words=words, client=client, location=location)
    finally:
        await client.aclose()


async def state_sourcing(db: AsyncSession, slug: str) -> IndustryAskOut:
    try:
        client = IndustryClient.from_settings()
    except SourcingNotConfigured:
        return IndustryAskOut(state="unavailable", slug=slug)
    try:
        return await state(db, slug, client)
    except SourcingError:
        return IndustryAskOut(state="unavailable", slug=slug)
    finally:
        await client.aclose()
