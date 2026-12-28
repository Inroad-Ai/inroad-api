"""Our copy of the published industries. Public data: no user id, so no
user filter here. Writes replace one industry inside the caller's
transaction; reads serve the Explore pages."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from typing import Any

from sqlalchemy import Select, delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.pipelines.industry_explore.models.industry import (
    ExplorePrimer,
    Industry,
    IndustryCompany,
    IndustryCountSnapshot,
    IndustryEvent,
    IndustryProblem,
)
from app.pipelines.industry_explore.schemas.sourcing import IndustryDetail

# Rows per insert: well under Postgres' 32,767 bind parameters.
CHUNK = 1000


async def versions(db: AsyncSession) -> dict[str, int]:
    rows = await db.execute(select(Industry.slug, Industry.version))
    return {slug: version for slug, version in rows.all()}


async def replace(db: AsyncSession, detail: IndustryDetail) -> bool:
    """Replaces one industry with a newer published version, in the caller's
    transaction. False (nothing written) when ours is the same or newer, so
    two copies racing can never step back."""
    package = detail.package
    current = await db.scalar(
        select(Industry.version).where(Industry.slug == detail.slug).with_for_update()
    )
    if current is not None and current >= detail.version:
        return False

    row: dict[str, Any] = {
        "slug": package.slug,
        "name": package.name,
        "blurb": package.blurb,
        "summary": package.summary,
        "sub_industries": [s.model_dump(mode="json") for s in package.sub_industries],
        "counts": package.counts.model_dump(mode="json"),
        "people": [p.model_dump(mode="json") for p in package.people],
        "communities": [c.model_dump(mode="json") for c in package.communities],
        "problems_shown_first": package.problems_shown_first,
        "missing": package.missing,
        "notes": package.notes,
        "version": detail.version,
        "published_at": detail.published_at,
    }
    statement = insert(Industry).values(row)
    await db.execute(
        statement.on_conflict_do_update(
            index_elements=["slug"],
            set_={
                **{k: statement.excluded[k] for k in row if k != "slug"},
                "copied_at": func.now(),
            },
        )
    )

    await db.execute(delete(IndustryCompany).where(IndustryCompany.industry_slug == detail.slug))
    companies = [
        {
            "industry_slug": detail.slug,
            **c.model_dump(mode="json", exclude={"sources"}),
            "sources": [s.model_dump(mode="json") for s in c.sources],
        }
        for c in package.companies
    ]
    for start in range(0, len(companies), CHUNK):
        await db.execute(insert(IndustryCompany).values(companies[start : start + CHUNK]))

    # A problem no longer published stays, inactive, so a saved link opens.
    await db.execute(
        update(IndustryProblem)
        .where(IndustryProblem.industry_slug == detail.slug)
        .values(active=False, position=None)
    )
    problems = [
        {
            "industry_slug": detail.slug,
            **p.model_dump(mode="json"),
            "position": position,
            "active": True,
        }
        for position, p in enumerate(package.problems)
    ]
    if problems:
        statement = insert(IndustryProblem).values(problems)
        await db.execute(
            statement.on_conflict_do_update(
                index_elements=["industry_slug", "slug"],
                set_={
                    k: statement.excluded[k]
                    for k in problems[0]
                    if k not in ("industry_slug", "slug")
                },
            )
        )

    # The feed only grows: the same event (same key) is never added twice.
    events = [{"industry_slug": detail.slug, **e.model_dump()} for e in package.events]
    for start in range(0, len(events), CHUNK):
        await db.execute(
            insert(IndustryEvent)
            .values(events[start : start + CHUNK])
            .on_conflict_do_nothing(index_elements=["industry_slug", "key"])
        )

    primer = package.primer
    primer_row: dict[str, Any] = {
        "industry_slug": detail.slug,
        "status": primer.status,
        "audience": primer.audience,
        "written_on": primer.written_on,
        "sections": [s.model_dump(mode="json") for s in primer.sections],
        "sources": [s.model_dump(mode="json") for s in primer.sources],
        "courses": [c.model_dump(mode="json") for c in primer.courses],
    }
    statement = insert(ExplorePrimer).values(primer_row)
    await db.execute(
        statement.on_conflict_do_update(
            index_elements=["industry_slug"],
            set_={k: statement.excluded[k] for k in primer_row if k != "industry_slug"},
        )
    )

    # The count history only grows: one row per published version, so the
    # page can show how the numbers moved. A re-copy of the same version adds
    # nothing (the early return above already guards a copy that is not newer).
    counts = package.counts
    await db.execute(
        insert(IndustryCountSnapshot)
        .values(
            industry_slug=detail.slug,
            version=detail.version,
            read_on=counts.read_on,
            published_at=detail.published_at,
            companies=counts.companies,
            funding_rounds_12m=counts.funding_rounds_12m,
            hiring_posts_90d=counts.hiring_posts_90d,
            known_year=counts.known_year,
            started_recent=counts.started_recent,
        )
        .on_conflict_do_nothing(index_elements=["industry_slug", "version"])
    )
    return True


async def all_industries(db: AsyncSession) -> list[Industry]:
    return list(await db.scalars(select(Industry).order_by(Industry.name)))


async def industry_page(db: AsyncSession, *, limit: int, offset: int) -> list[Industry]:
    query = select(Industry).order_by(Industry.name, Industry.slug).limit(limit).offset(offset)
    return list(await db.scalars(query))


async def count_industries(db: AsyncSession) -> int:
    return await db.scalar(select(func.count()).select_from(Industry)) or 0


async def industry(db: AsyncSession, slug: str) -> Industry | None:
    return await db.get(Industry, slug)


async def companies(
    db: AsyncSession,
    slug: str,
    *,
    domains: Sequence[str] | None = None,
    limit: int | None = None,
    offset: int = 0,
) -> list[IndustryCompany]:
    query = select(IndustryCompany).where(IndustryCompany.industry_slug == slug)
    if domains is not None:
        query = query.where(IndustryCompany.domain.in_(domains))
    query = query.order_by(IndustryCompany.name, IndustryCompany.domain).offset(offset)
    if limit is not None:
        query = query.limit(limit)
    return list(await db.scalars(query))


async def active_problems(db: AsyncSession, slug: str) -> list[IndustryProblem]:
    return list(
        await db.scalars(
            select(IndustryProblem)
            .where(IndustryProblem.industry_slug == slug, IndustryProblem.active.is_(True))
            .order_by(IndustryProblem.position)
        )
    )


async def problem(db: AsyncSession, slug: str, problem_slug: str) -> IndustryProblem | None:
    return await db.get(IndustryProblem, (slug, problem_slug))


def _feed(slug: str, kind: str | None) -> Select[tuple[IndustryEvent]]:
    query = select(IndustryEvent).where(IndustryEvent.industry_slug == slug)
    return query.where(IndustryEvent.kind == kind) if kind else query


async def events(
    db: AsyncSession, slug: str, *, kind: str | None, since: date, before: date | None
) -> list[IndustryEvent]:
    """Events that happened in [since, before), newest day first."""
    query = _feed(slug, kind).where(IndustryEvent.happened_on >= since)
    if before is not None:
        query = query.where(IndustryEvent.happened_on < before)
    query = query.order_by(IndustryEvent.happened_on.desc(), IndustryEvent.key)
    return list(await db.scalars(query))


async def newest_before(
    db: AsyncSession, slug: str, *, kind: str | None, before: date
) -> date | None:
    """The newest day with an event before `before`, for "older days"."""
    return await db.scalar(
        select(func.max(IndustryEvent.happened_on)).where(
            IndustryEvent.industry_slug == slug,
            *((IndustryEvent.kind == kind,) if kind else ()),
            IndustryEvent.happened_on < before,
        )
    )


async def primer(db: AsyncSession, slug: str) -> ExplorePrimer | None:
    return await db.get(ExplorePrimer, slug)


async def count_history(
    db: AsyncSession, slug: str, *, limit: int = 24
) -> list[IndustryCountSnapshot]:
    """The last `limit` published versions' counts, newest version first."""
    return list(
        await db.scalars(
            select(IndustryCountSnapshot)
            .where(IndustryCountSnapshot.industry_slug == slug)
            .order_by(IndustryCountSnapshot.version.desc())
            .limit(limit)
        )
    )


async def shared_companies(db: AsyncSession, slug: str) -> dict[str, int]:
    """Other industries and how many of this one's companies they also hold."""
    mine = select(IndustryCompany.domain).where(IndustryCompany.industry_slug == slug)
    rows = await db.execute(
        select(IndustryCompany.industry_slug, func.count())
        .where(IndustryCompany.domain.in_(mine), IndustryCompany.industry_slug != slug)
        .group_by(IndustryCompany.industry_slug)
    )
    return {other: count for other, count in rows}
