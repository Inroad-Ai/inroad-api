"""Cross-user company reads used only by the feature-flagged admin API."""

from __future__ import annotations

from datetime import datetime
from typing import NamedTuple

from sqlalchemy import Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.company import Company
from app.models.research_run import ResearchRun


class CompanyDomainSummary(NamedTuple):
    domain: str
    saved_by_count: int
    last_research_at: datetime | None


def _domain_summaries() -> Select:
    return (
        select(
            Company.domain,
            func.count(func.distinct(Company.id)),
            func.max(ResearchRun.created_at),
        )
        .outerjoin(ResearchRun, ResearchRun.company_id == Company.id)
        .group_by(Company.domain)
    )


async def list_domains_page(
    db: AsyncSession, *, query: str | None, after_domain: str | None, limit: int
) -> list[CompanyDomainSummary]:
    statement = _domain_summaries().order_by(Company.domain).limit(limit + 1)
    if query:
        # ILIKE wildcards are escaped so the filter is always a literal prefix.
        escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        statement = statement.where(Company.domain.ilike(f"{escaped}%", escape="\\"))
    if after_domain is not None:
        statement = statement.where(Company.domain > after_domain)
    return [CompanyDomainSummary(*row) for row in await db.execute(statement)]


async def domain_summary(db: AsyncSession, *, domain: str) -> CompanyDomainSummary | None:
    row = (await db.execute(_domain_summaries().where(Company.domain == domain))).one_or_none()
    return CompanyDomainSummary(*row) if row is not None else None


async def latest_saved_company(db: AsyncSession, *, domain: str) -> Company | None:
    return await db.scalar(
        select(Company)
        .where(Company.domain == domain)
        .order_by(Company.updated_at.desc(), Company.id.desc())
        .limit(1)
    )
