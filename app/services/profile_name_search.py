"""Search by name on the profile page. It runs only when the person asks, sends only
what `NameSearchOut.sends` lists, and saves nothing to the profile without their yes."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit
from uuid import UUID

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import rate_limit
from app.core.analytics import Event, capture
from app.core.errors import AppError
from app.core.rate_limit_policies import PROFILE_NAME_SEARCH_PER_USER
from app.core.settings import settings
from app.db import profile_name_matches as matches_db
from app.models.profile import Profile
from app.models.profile_name_match import ProfileNameMatch
from app.schemas.profile import ProfileOut
from app.schemas.profile_name_search import NameMatch, NameSearchDecisionOut, NameSearchOut
from app.services import profile as profile_service
from app.services import profile_edits
from app.services.onboarding.sources import name_search

logger = logging.getLogger(__name__)

# A page nobody answered for may be about a stranger, so it is not kept for long.
KEEP_UNANSWERED = timedelta(days=30)
_DAY_SECONDS = 24 * 3600
_DAY_KEY = "inroad:name-search:day"

_COLUMNS = {"linkedin": "linkedin_url", "github": "github_url", "x": "x_url"}

_OFF = AppError("name_search_off", "Searching by name is switched off.", status_code=409)
_NEEDS_DETAILS = AppError(
    "name_search_needs_details",
    "Add your company or city first, so we can tell you apart from others with your name.",
    status_code=409,
)
_SPENT = AppError(
    "name_search_spent",
    "Searching by name has reached its limit for today. Try again tomorrow.",
    status_code=429,
)
_DOWN = AppError(
    "name_search_unavailable",
    "The web search did not answer. Try again in a few minutes.",
    status_code=503,
)


def _on() -> bool:
    return settings.profile_name_search_enabled and bool(settings.tavily_api_key)


def _person(profile: Profile) -> name_search.Person | None:
    jobs = (profile.resume_parsed_json or {}).get("work_history") or []
    company = profile.company or next((job.get("company") for job in jobs[:1]), None)
    return name_search.person(
        first_name=profile.first_name,
        last_name=profile.last_name,
        company=company,
        location=profile.location,
    )


def _present(row: ProfileNameMatch) -> NameMatch:
    return NameMatch(
        id=row.id,
        kind=row.kind,
        label=name_search.label(row.kind, row.title or ""),
        title=row.title or "",
        url=row.url or "",
        reason=row.reason or "",
    )


def _open(profile: Profile, row: ProfileNameMatch) -> bool:
    """A link found by name never replaces one the profile already has."""
    column = _COLUMNS.get(row.kind)
    return row.status == "suggested" and (column is None or not getattr(profile, column))


async def _rows(db: AsyncSession, *, user_id: UUID) -> list[ProfileNameMatch]:
    return await matches_db.list_kept(
        db, user_id=user_id, suggested_since=datetime.now(UTC) - KEEP_UNANSWERED
    )


async def _state(db: AsyncSession, profile: Profile) -> NameSearchOut:
    who = _person(profile)
    rows = await _rows(db, user_id=profile.user_id)
    return NameSearchOut(
        status="off" if not _on() else "ready" if who else "needs_details",
        sends=[who.name, who.detail] if who and who.detail and _on() else [],
        maybe=[_present(row) for row in rows if _open(profile, row)],
        confirmed=[
            _present(row) for row in rows if row.status == "confirmed" and row.kind == "page"
        ],
    )


async def get(db: AsyncSession, *, user_id: UUID) -> NameSearchOut:
    return await _state(db, await profile_service.get_profile(db, user_id=user_id))


async def _reserve() -> None:
    """Counts one search against the day's allowance for everyone. Credits are spent
    by the call, so a count that cannot be read stops the search."""
    try:
        count, _ = await rate_limit.store.increment(_DAY_KEY, _DAY_SECONDS)
    except rate_limit.RateLimitStoreUnavailable as exc:
        raise _DOWN from exc
    if count > settings.profile_name_search_daily_cap:
        logger.warning("name search: daily allowance spent")
        raise _SPENT


def _own_hosts(profile: Profile) -> set[str]:
    host = urlsplit(profile.portfolio_url or "").hostname or ""
    return {host.lower().removeprefix("www.")} - {""}


async def search(db: AsyncSession, *, user_id: UUID, http: httpx.AsyncClient) -> NameSearchOut:
    profile = await profile_service.get_profile(db, user_id=user_id)
    if not _on():
        raise _OFF
    who = _person(profile)
    if who is None:
        raise _NEEDS_DETAILS
    await rate_limit.enforce(PROFILE_NAME_SEARCH_PER_USER, str(user_id))
    await _reserve()
    try:
        found = await name_search.search(http, who, own_hosts=_own_hosts(profile))
    except name_search.NameSearchFailed as exc:
        raise _DOWN from exc

    now = datetime.now(UTC)
    await matches_db.add(
        db,
        user_id=user_id,
        rows=[
            {
                "url_key": name_search.url_key(match.url),
                "kind": match.kind,
                "url": match.url,
                "title": match.title,
                "reason": match.reason,
                # A step apart, so they are listed best first.
                "found_at": now + timedelta(microseconds=place),
            }
            for place, match in enumerate(found)
        ],
    )
    logger.info("name search finished: %d possible matches", len(found))
    return await _state(db, profile)


async def decide(
    db: AsyncSession, *, user_id: UUID, yes: list[UUID], no: list[UUID]
) -> NameSearchDecisionOut:
    """A yes keeps a page, or fills an empty profile link. A no forgets what the page
    said. Saying no to a page already kept removes it."""
    profile = await profile_service.get_profile(db, user_id=user_id)
    refused = set(no)
    chosen = [
        row
        for row in await _rows(db, user_id=user_id)
        if row.id in set(yes) - refused and _open(profile, row)
    ]
    columns: dict[str, str | None] = {}
    confirmed: list[UUID] = []
    for row in chosen:
        column = _COLUMNS.get(row.kind)
        if column in columns:
            continue  # Two profiles on one site: the first yes is kept, the other still waits.
        if column:
            columns[column] = row.url
        confirmed.append(row.id)

    if columns:
        profile = await profile_edits.apply(db, user_id=user_id, columns=columns)
        capture(Event.profile_updated, user_id=user_id)
    if confirmed:
        await matches_db.confirm(db, user_id=user_id, ids=confirmed)
    if refused:
        await matches_db.refuse(db, user_id=user_id, ids=list(refused))
    return NameSearchDecisionOut(
        profile=ProfileOut.from_profile(profile), search=await _state(db, profile)
    )


async def purge_unanswered(db: AsyncSession) -> int:
    return await matches_db.purge_unanswered(db, before=datetime.now(UTC) - KEEP_UNANSWERED)
