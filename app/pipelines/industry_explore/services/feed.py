"""The Home feed: news about the people a user follows and the companies,
problems and industries they saved, plus the newest news everywhere."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import saved_items as saved_db
from app.models.saved_item import SavedItem
from app.pipelines.industry_explore.models.industry import (
    Industry,
    IndustryEvent,
    IndustryProblem,
)
from app.pipelines.industry_explore.schemas.explore import FeedItem, FeedOut
from app.pipelines.industry_explore.services.explore import FEED_WINDOW_DAYS

FEED_SIZE = 12
NEWEST_SIZE = 6
SAVED_READ = 500


def _item(e: IndustryEvent, names: dict[str, str], because: str | None) -> FeedItem:
    return FeedItem(
        key=e.key,
        kind=e.kind,  # type: ignore[arg-type]
        title=e.title,
        domain=e.domain,
        company_name=e.company_name,
        happened_on=e.happened_on,
        proof=e.proof,
        source_url=e.source_url,
        source_name=e.source_name,
        industry_slug=e.industry_slug,
        industry_name=names.get(e.industry_slug, e.industry_slug),
        because=because,
    )


async def _reasons(
    db: AsyncSession, saved: list[SavedItem], industries: list[Industry]
) -> tuple[dict[str, str], dict[str, str]]:
    """(domain -> why, industry slug -> why) for everything followed or saved."""
    people = {p["key"]: p for i in industries for p in i.people if isinstance(p.get("key"), str)}
    names = {i.slug: i.name for i in industries}
    by_domain: dict[str, str] = {}
    by_industry: dict[str, str] = {}
    problems: list[tuple[str, str, str]] = []
    for row in saved:
        if row.kind == "person" and row.relation == "followed" and row.key in people:
            person = people[row.key]
            domains = [person["domain"]] if person.get("domain") else person.get("backs", [])
            for domain in domains:
                by_domain.setdefault(domain, f"You follow {row.title}")
        elif row.kind == "company":
            by_domain.setdefault(row.key, f"You saved {row.title}")
        elif row.kind == "industry" and row.key in names:
            by_industry.setdefault(row.key, f"You follow {names[row.key]}")
        elif row.kind == "problem" and ":" in row.key:
            industry, problem = row.key.split(":", 1)
            problems.append((industry, problem, row.title))
    for industry, problem, title in problems:
        found = await db.get(IndustryProblem, (industry, problem))
        for domain in found.domains if found else []:
            by_domain.setdefault(domain, f"Works on {title}, which you follow")
    return by_domain, by_industry


async def get_feed(db: AsyncSession, user_id: UUID, *, today: datetime | None = None) -> FeedOut:
    since = (today or datetime.now(UTC)).date() - timedelta(days=FEED_WINDOW_DAYS)
    industries = list(await db.scalars(select(Industry)))
    names = {i.slug: i.name for i in industries}
    saved = await saved_db.list_items(db, user_id=user_id, limit=SAVED_READ)
    by_domain, by_industry = await _reasons(db, saved, industries)

    recent = (
        select(IndustryEvent)
        .where(IndustryEvent.happened_on >= since)
        .order_by(IndustryEvent.happened_on.desc(), IndustryEvent.key)
    )
    items: list[FeedItem] = []
    if by_domain or by_industry:
        ours = await db.scalars(
            recent.where(
                IndustryEvent.domain.in_(list(by_domain))
                | IndustryEvent.industry_slug.in_(list(by_industry))
            ).limit(FEED_SIZE * 4)
        )
        seen: set[str] = set()
        for e in ours:
            if e.key in seen:
                continue
            seen.add(e.key)
            items.append(
                _item(e, names, by_domain.get(e.domain) or by_industry.get(e.industry_slug))
            )
            if len(items) >= FEED_SIZE:
                break

    shown = {i.key for i in items}
    newest: list[FeedItem] = []
    for e in await db.scalars(recent.limit(NEWEST_SIZE * 4)):
        if e.key in shown:
            continue
        shown.add(e.key)
        newest.append(_item(e, names, None))
        if len(newest) >= NEWEST_SIZE:
            break

    following = sum(
        1
        for row in saved
        if row.kind in {"company", "problem", "industry"}
        or (row.kind == "person" and row.relation == "followed")
    )
    return FeedOut(following=following, items=items, newest=newest)
