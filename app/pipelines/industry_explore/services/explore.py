"""The Explore pages' reads (LLD step 11). Only our own copy, never a call
to sourcing and never a model call, so every page opens fast."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.pipelines.industry_explore.db import industries as industries_db
from app.pipelines.industry_explore.models.industry import (
    Industry,
    IndustryCompany,
    IndustryCountSnapshot,
)
from app.pipelines.industry_explore.schemas.explore import (
    ApproachOut,
    CompanyCard,
    CountPoint,
    IndustryCard,
    IndustryChangesOut,
    IndustryList,
    IndustryOut,
    MoveOut,
    MovingOut,
    PeopleOut,
    PrimerOut,
    ProblemCard,
    ProblemOut,
    SoftwareRoleOut,
)
from app.pipelines.industry_explore.schemas.sourcing import (
    PublishedCommunity,
    PublishedCounts,
    PublishedCourse,
    PublishedLatestFunding,
    PublishedPerson,
    PublishedPrimerSection,
    PublishedPrimerSource,
    PublishedSourceRef,
)

# The feed opens on the last 30 days (PDF 10, E-06); older days on scroll.
FEED_WINDOW_DAYS = 30
# Page sizes: the defaults are what a page shows, the maximums are hard caps.
INDUSTRY_PAGE, INDUSTRY_PAGE_MAX = 100, 200
COMPANY_PAGE, COMPANY_PAGE_MAX = 100, 500

_NO_INDUSTRY = AppError("industry_not_found", "We do not cover that industry yet.", status_code=404)
_NO_PROBLEM = AppError("problem_not_found", "No such problem in this industry.", status_code=404)


async def _industry(db: AsyncSession, slug: str) -> Industry:
    row = await industries_db.industry(db, slug)
    if row is None:
        raise _NO_INDUSTRY
    return row


def _card(c: IndustryCompany) -> CompanyCard:
    return CompanyCard(
        domain=c.domain,
        name=c.name,
        sub_industry=c.sub_industry,
        problem=c.problem,
        problem_slug=c.problem_slug,
        approach=c.approach,
        one_line=c.one_line,
        quote=c.quote,
        quote_url=c.quote_url,
        sources=[PublishedSourceRef.model_validate(s) for s in c.sources],
        role_words=c.role_words,
        software_roles_90d=c.software_roles_90d,
        funding_rounds_12m=c.funding_rounds_12m,
        hiring_posts_90d=c.hiring_posts_90d,
        founded_year=c.founded_year,
        team_size=c.team_size,
        country=c.country,
        charge=c.charge,
        charge_url=c.charge_url,
        latest_funding=(
            PublishedLatestFunding.model_validate(c.latest_funding) if c.latest_funding else None
        ),
    )


async def list_industries(
    db: AsyncSession, *, limit: int = INDUSTRY_PAGE, offset: int = 0
) -> IndustryList:
    cards = []
    for row in await industries_db.industry_page(db, limit=limit, offset=offset):
        counts = PublishedCounts.model_validate(row.counts)
        cards.append(
            IndustryCard(
                slug=row.slug,
                name=row.name,
                blurb=row.blurb,
                companies=counts.companies,
                funding_rounds_12m=counts.funding_rounds_12m,
                hiring_posts_90d=counts.hiring_posts_90d,
                read_on=counts.read_on,
                version=row.version,
            )
        )
    total = await industries_db.count_industries(db)
    return IndustryList(
        industries=cards,
        total=total,
        limit=limit,
        offset=offset,
        has_more=offset + len(cards) < total,
    )


async def get_industry(
    db: AsyncSession, slug: str, *, companies_limit: int = COMPANY_PAGE, companies_offset: int = 0
) -> IndustryOut:
    row = await _industry(db, slug)
    counts = PublishedCounts.model_validate(row.counts)
    problems = await industries_db.active_problems(db, slug)
    # One more than the page, to know whether another page follows.
    companies = await industries_db.companies(
        db, slug, limit=companies_limit + 1, offset=companies_offset
    )
    primer = await industries_db.primer(db, slug)
    return IndustryOut(
        slug=row.slug,
        name=row.name,
        blurb=row.blurb,
        summary=row.summary,
        sub_industries=counts.by_sub_industry,
        companies_total=counts.companies,
        funding_rounds_12m=counts.funding_rounds_12m,
        hiring_posts_90d=counts.hiring_posts_90d,
        sources_note=counts.sources_note,
        read_on=counts.read_on,
        problems=[
            ProblemCard(
                slug=p.slug,
                title=p.title,
                summary=p.summary,
                kind=p.kind,  # type: ignore[arg-type]
                company_count=len(p.domains),
            )
            for p in problems
        ],
        problems_shown_first=row.problems_shown_first,
        companies=[_card(c) for c in companies[:companies_limit]],
        companies_limit=companies_limit,
        companies_offset=companies_offset,
        companies_has_more=len(companies) > companies_limit,
        primer_ready=primer is not None and primer.status == "ready",
        missing=row.missing,
        notes=row.notes,
        version=row.version,
        published_at=row.published_at,
    )


async def get_problem(db: AsyncSession, slug: str, problem_slug: str) -> ProblemOut:
    row = await _industry(db, slug)
    problem = await industries_db.problem(db, slug, problem_slug)
    if problem is None:
        raise _NO_PROBLEM
    # An inactive problem keeps its old domains; show the ones still here.
    cards = {
        c.domain: _card(c) for c in await industries_db.companies(db, slug, domains=problem.domains)
    }
    placed: set[str] = set()
    approaches = []
    for approach in problem.approaches:
        members = [cards[d] for d in approach.get("domains", []) if d in cards]
        placed.update(c.domain for c in members)
        approaches.append(
            ApproachOut(
                slug=approach["slug"],
                name=approach["name"],
                software_roles_90d=approach.get("software_roles_90d", 0),
                companies=members,
            )
        )
    return ProblemOut(
        industry_slug=slug,
        industry_name=row.name,
        slug=problem.slug,
        title=problem.title,
        summary=problem.summary,
        kind=problem.kind,  # type: ignore[arg-type]
        active=problem.active,
        software_fit=problem.software_fit,
        software_roles_90d=problem.software_roles_90d,
        software_roles=[SoftwareRoleOut.model_validate(r) for r in problem.software_roles or []],
        approaches=approaches,
        other_companies=[c for d, c in sorted(cards.items()) if d not in placed],
    )


def _point(s: IndustryCountSnapshot) -> CountPoint:
    return CountPoint(
        version=s.version,
        read_on=s.read_on,
        published_at=s.published_at,
        companies=s.companies,
        funding_rounds_12m=s.funding_rounds_12m,
        hiring_posts_90d=s.hiring_posts_90d,
        known_year=s.known_year,
        started_recent=s.started_recent,
    )


async def get_changes(db: AsyncSession, slug: str) -> IndustryChangesOut:
    row = await _industry(db, slug)
    points = [_point(s) for s in await industries_db.count_history(db, slug)]
    if not points:
        # An industry copied before this feature shipped has no snapshot yet;
        # fall back to its live counts so the page still opens.
        counts = PublishedCounts.model_validate(row.counts)
        points = [
            CountPoint(
                version=row.version,
                read_on=counts.read_on,
                published_at=row.published_at,
                companies=counts.companies,
                funding_rounds_12m=counts.funding_rounds_12m,
                hiring_posts_90d=counts.hiring_posts_90d,
                known_year=counts.known_year,
                started_recent=counts.started_recent,
            )
        ]
    return IndustryChangesOut(
        industry_slug=slug,
        name=row.name,
        current=points[0],
        previous=points[1] if len(points) > 1 else None,
        history=points,
    )


async def get_people(db: AsyncSession, slug: str) -> PeopleOut:
    row = await _industry(db, slug)
    return PeopleOut(
        industry_slug=slug,
        people=[PublishedPerson.model_validate(p) for p in row.people],
        communities=[PublishedCommunity.model_validate(c) for c in row.communities],
    )


async def get_moving(
    db: AsyncSession,
    slug: str,
    *,
    kind: str | None,
    before: date | None,
    today: date | None = None,
) -> MovingOut:
    """One window of the feed, newest day first. Without `before` it is the
    last 30 days; with it, the 30 days that end at the newest older event."""
    await _industry(db, slug)
    end = before
    if end is None:
        start = (today or datetime.now(UTC).date()) - timedelta(days=FEED_WINDOW_DAYS)
    else:
        newest = await industries_db.newest_before(db, slug, kind=kind, before=end)
        start = (newest or end) - timedelta(days=FEED_WINDOW_DAYS - 1)
    rows = await industries_db.events(db, slug, kind=kind, since=start, before=end)
    older = await industries_db.newest_before(db, slug, kind=kind, before=start)
    return MovingOut(
        industry_slug=slug,
        since=start,
        before=end,
        items=[
            MoveOut(
                key=e.key,
                kind=e.kind,  # type: ignore[arg-type]
                title=e.title,
                domain=e.domain,
                company_name=e.company_name,
                happened_on=e.happened_on,
                proof=e.proof,
                source_url=e.source_url,
                source_name=e.source_name,
            )
            for e in rows
        ],
        older_before=start if older is not None else None,
    )


async def get_primer(db: AsyncSession, slug: str) -> PrimerOut:
    row = await _industry(db, slug)
    primer = await industries_db.primer(db, slug)
    if primer is None:
        return PrimerOut(
            industry_slug=slug, industry_name=row.name, status="not_ready", audience="software",
            written_on=None, sections=[], sources=[], courses=[],
        )  # fmt: skip
    return PrimerOut(
        industry_slug=slug,
        industry_name=row.name,
        status=primer.status,  # type: ignore[arg-type]
        audience=primer.audience,
        written_on=primer.written_on,
        sections=[PublishedPrimerSection.model_validate(s) for s in primer.sections],
        sources=[PublishedPrimerSource.model_validate(s) for s in primer.sources],
        courses=[PublishedCourse.model_validate(c) for c in primer.courses],
    )
