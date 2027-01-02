"""No RLS backstop on this database, so every query here filters by user_id
explicitly. That filter is the authorization boundary, not a convenience."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    ColumnElement,
    Date,
    case,
    cast,
    delete,
    func,
    literal_column,
    or_,
    select,
    update,
)
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.paging import total_from_page
from app.models.company import IN_OTHER_CITY, Company
from app.models.research_run import ResearchRun
from app.schemas.company import CompanySort

_ISO_DATE = r"^\d{4}-\d{2}-\d{2}"

# The search's own order (match_discovery.rank), kept on the page: a job in another
# city comes after the ones the person can reach, whatever it scores.
_IN_OTHER_CITY = IN_OTHER_CITY

_SORT_TO_COLUMNS = {
    CompanySort.updated_desc: (Company.updated_at.desc(),),
    CompanySort.updated_asc: (Company.updated_at.asc(),),
    CompanySort.created_desc: (Company.created_at.desc(),),
    CompanySort.created_asc: (Company.created_at.asc(),),
    CompanySort.domain_asc: (Company.domain.asc(),),
    CompanySort.domain_desc: (Company.domain.desc(),),
    CompanySort.fit_desc: (_IN_OTHER_CITY, Company.fit_score.desc().nulls_last()),
    # Older rows hold the post's own words instead of a date: after every dated one.
    CompanySort.posted_desc: (
        case(
            (Company.matched_posted_text.op("~")(_ISO_DATE), Company.matched_posted_text),
            else_=None,
        )
        .desc()
        .nulls_last(),
    ),
}

# Backslash-escape LIKE's own wildcards so a domain containing "_" matches
# literally rather than as "any character".
_LIKE_ESCAPE = "\\"


def _like_pattern(search: str) -> str:
    escaped = (
        search.replace(_LIKE_ESCAPE, _LIKE_ESCAPE * 2)
        .replace("%", f"{_LIKE_ESCAPE}%")
        .replace("_", f"{_LIKE_ESCAPE}_")
    )
    return f"%{escaped}%"


async def list_domains(db: AsyncSession, *, user_id: UUID, goal_id: UUID) -> set[str]:
    """Every domain this user already has saved - the company-match
    pipeline's dedup check against re-surfacing a company they already
    have."""
    result = await db.execute(
        select(Company.domain).where(Company.user_id == user_id, Company.goal_id == goal_id)
    )
    return set(result.scalars().all())


async def ids_by_domain(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID
) -> dict[str, tuple[UUID, str]]:
    """This user's companies by domain: (company id, stage)."""
    result = await db.execute(
        select(Company.domain, Company.id, Company.stage).where(
            Company.user_id == user_id, Company.goal_id == goal_id
        )
    )
    return {domain: (company_id, stage) for domain, company_id, stage in result.all()}


async def followed_domains(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, limit: int
) -> list[str]:
    """The user's saved companies still in play: closed and rejected ones are
    not followed for opportunity alerts."""
    result = await db.execute(
        select(Company.domain)
        .where(
            Company.user_id == user_id,
            Company.goal_id == goal_id,
            Company.stage.not_in(("closed", "rejected")),
        )
        .distinct()
        .order_by(Company.domain)
        .limit(limit)
    )
    return list(result.scalars().all())


def _list_filters(
    *,
    user_id: UUID,
    goal_id: UUID,
    search: str | None,
    stage: str | None,
    workplace: str | None,
    posted_since: date | None,
    saved_before: datetime | None,
) -> list[ColumnElement[bool]]:
    filters = [Company.user_id == user_id, Company.goal_id == goal_id]
    if search:
        like = _like_pattern(search)
        filters.append(
            or_(
                Company.domain.ilike(like, escape=_LIKE_ESCAPE),
                Company.homepage_title.ilike(like, escape=_LIKE_ESCAPE),
                Company.matched_role_title.ilike(like, escape=_LIKE_ESCAPE),
                Company.match_facts["place"].astext.ilike(like, escape=_LIKE_ESCAPE),
            )
        )
    if workplace:
        filters.append(Company.match_facts["workplace"].astext == workplace)
    if posted_since:
        filters += [
            Company.matched_posted_text.op("~")(_ISO_DATE),
            Company.matched_posted_text >= posted_since.isoformat(),
        ]
    if saved_before:
        filters.append(Company.created_at < saved_before)
    if stage:
        filters.append(Company.stage == stage)
    return filters


async def _page(
    db: AsyncSession,
    filters: list[ColumnElement[bool]],
    *,
    sort: CompanySort,
    offset: int,
    limit: int,
) -> list[Company]:
    result = await db.execute(
        select(Company)
        .where(*filters)
        .order_by(*_SORT_TO_COLUMNS[sort], Company.domain)
        .offset(offset)
        .limit(limit)
    )
    return list(result.scalars().all())


async def list_companies(
    db: AsyncSession,
    *,
    user_id: UUID,
    goal_id: UUID,
    search: str | None,
    stage: str | None,
    sort: CompanySort,
    page: int,
    page_size: int,
    workplace: str | None = None,
    posted_since: date | None = None,
    saved_before: datetime | None = None,
) -> tuple[list[Company], int]:
    """Returns (rows, total_count) for one page of the caller's companies."""
    filters = _list_filters(
        user_id=user_id,
        goal_id=goal_id,
        search=search,
        stage=stage,
        workplace=workplace,
        posted_since=posted_since,
        saved_before=saved_before,
    )
    offset = (page - 1) * page_size
    rows = await _page(db, filters, sort=sort, offset=offset, limit=page_size)
    total = total_from_page(rows, offset=offset, limit=page_size)
    if total is None:
        total = await db.scalar(select(func.count()).select_from(Company).where(*filters))
    return rows, total or 0


async def first_companies(
    db: AsyncSession,
    *,
    user_id: UUID,
    goal_id: UUID,
    stage: str | None,
    sort: CompanySort,
    limit: int,
) -> list[Company]:
    """The first `limit` companies, for readers that do not need how many there are."""
    filters = _list_filters(
        user_id=user_id,
        goal_id=goal_id,
        search=None,
        stage=stage,
        workplace=None,
        posted_since=None,
        saved_before=None,
    )
    return await _page(db, filters, sort=sort, offset=0, limit=limit)


async def list_matched(db: AsyncSession, *, user_id: UUID, goal_id: UUID) -> list[Company]:
    """Companies saved for a job the search found."""
    result = await db.execute(
        select(Company).where(
            Company.user_id == user_id,
            Company.goal_id == goal_id,
            Company.matched_role_title.is_not(None),
        )
    )
    return list(result.scalars().all())


async def without_opening(db: AsyncSession, *, user_id: UUID, company_ids: list[UUID]) -> set[UUID]:
    """Those of these companies saved with no job: a site that was checked, no more."""
    if not company_ids:
        return set()
    result = await db.execute(
        select(Company.id).where(
            Company.user_id == user_id,
            Company.id.in_(company_ids),
            Company.matched_role_title.is_(None),
        )
    )
    return set(result.scalars().all())


async def goals_with_matches(db: AsyncSession, *, user_id: UUID) -> list[UUID]:
    result = await db.execute(
        select(Company.goal_id)
        .where(Company.user_id == user_id, Company.matched_role_title.is_not(None))
        .distinct()
    )
    return list(result.scalars().all())


async def set_match(
    db: AsyncSession, *, user_id: UUID, company_id: UUID, values: dict[str, Any]
) -> None:
    """Does not commit, and keeps updated_at: the company itself did not change."""
    await db.execute(
        update(Company)
        .where(Company.id == company_id, Company.user_id == user_id)
        .values(**values, updated_at=Company.updated_at)
    )


async def count_by_stage(db: AsyncSession, *, user_id: UUID, goal_id: UUID) -> dict[str, int]:
    rows = await db.execute(
        select(Company.stage, func.count())
        .where(Company.user_id == user_id, Company.goal_id == goal_id)
        .group_by(Company.stage)
    )
    return {str(stage): count for stage, count in rows}


async def get_company(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, company_id: UUID
) -> Company | None:
    """None whether the row is missing or just someone else's: a guessed id
    must not confirm another user's data exists."""
    result = await db.execute(
        select(Company).where(
            Company.id == company_id, Company.user_id == user_id, Company.goal_id == goal_id
        )
    )
    return result.scalar_one_or_none()


async def upsert_company(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, domain: str, values: dict[str, Any]
) -> Company:
    """`values` excludes stage/contacted_at/notes, and the DO UPDATE arm only
    writes the keys it's given, so re-researching can't reset pipeline state.

    Does not commit: the caller pairs this with a research_runs insert and
    commits both together, so a company is never saved without its run.
    """
    # ON CONFLICT targets (user_id, goal_id, domain), which is also what scopes the
    # update - a caller can only ever land on their own row.
    # updated_at is set by hand because onupdate=now() never fires on the DO
    # UPDATE arm of an upsert.
    statement = (
        insert(Company)
        .values(user_id=user_id, goal_id=goal_id, domain=domain, **values)
        .on_conflict_do_update(
            index_elements=[Company.user_id, Company.goal_id, Company.domain],
            set_={**values, "updated_at": func.now()},
        )
        .returning(Company)
    )
    # Without populate_existing, RETURNING hands back the identity map's
    # pre-update instance and the change appears to no-op.
    result = await db.execute(statement, execution_options={"populate_existing": True})
    return result.scalar_one()


async def delete_if_unresearched(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, company_id: UUID
) -> bool:
    """Removes a saved match nothing was ever researched for. A company with
    any research run stays, whoever saved it."""
    researched = select(ResearchRun.id).where(ResearchRun.company_id == Company.id).exists()
    result = await db.execute(
        delete(Company).where(
            Company.id == company_id,
            Company.user_id == user_id,
            Company.goal_id == goal_id,
            ~researched,
        )
    )
    return result.rowcount > 0


async def update_company(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, company_id: UUID, values: dict[str, Any]
) -> Company | None:
    """None rather than raising when the row isn't the caller's, so callers
    can phrase their own 404. user_id is in the WHERE clause, not just checked
    beforehand, so the write itself can't cross accounts."""
    statement = (
        update(Company)
        .where(Company.id == company_id, Company.user_id == user_id, Company.goal_id == goal_id)
        .values(**values, updated_at=func.now())
        .returning(Company)
    )
    # Without populate_existing, RETURNING hands back the identity map's
    # pre-update instance and the change appears to no-op.
    result = await db.execute(statement, execution_options={"populate_existing": True})
    company = result.scalar_one_or_none()
    await db.commit()
    return company


async def overview_counts(
    db: AsyncSession,
    *,
    user_id: UUID,
    goal_id: UUID,
    weeks_from: date,
    contacted_since: datetime,
    contacted_prior: datetime,
) -> list[tuple[str, date | None, int, int, int]]:
    """Counted by stage and UTC week saved, in one read: (stage, week's Monday or None
    when before `weeks_from`, companies, contacted since, contacted in the window before)."""
    saved = func.timezone("UTC", Company.created_at)
    week = cast(
        case((cast(saved, Date) >= weeks_from, func.date_trunc("week", saved)), else_=None), Date
    ).label("week")
    result = await db.execute(
        select(
            Company.stage,
            week,
            func.count(),
            func.count().filter(Company.contacted_at >= contacted_since),
            func.count().filter(
                Company.contacted_at >= contacted_prior, Company.contacted_at < contacted_since
            ),
        )
        .where(Company.user_id == user_id, Company.goal_id == goal_id)
        .group_by(Company.stage, literal_column("week"))
    )
    return [tuple(row) for row in result.all()]
