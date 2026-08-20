"""The one table in this codebase intentionally not user_id-scoped: jobs
holds a shared pool of public postings, deduped across every user's research
on (domain, external_id), not owned data behind the per-user authorization
boundary the rest of db/ enforces."""

from __future__ import annotations

from typing import Optional

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.job import Job
from app.schemas.dossier import RolePosting
from app.utils.ids import synthetic_external_id

_LIKE_ESCAPE = "\\"


def _like_pattern(search: str) -> str:
    escaped = (
        search.replace(_LIKE_ESCAPE, _LIKE_ESCAPE * 2)
        .replace("%", f"{_LIKE_ESCAPE}%")
        .replace("_", f"{_LIKE_ESCAPE}_")
    )
    return f"%{escaped}%"


async def upsert_jobs(
    db: AsyncSession,
    *,
    domain: str,
    company_name: str,
    source: Optional[str],
    postings: list[RolePosting],
) -> None:
    """Bulk upsert on (domain, external_id). Does not commit: the caller
    pairs this with the rest of the research-save transaction and commits
    once."""
    if not postings:
        return
    rows = [
        {
            "domain": domain,
            "company_name": company_name,
            "external_id": posting.external_id
            or synthetic_external_id(domain, posting.title),
            "title": posting.title,
            "url": posting.url,
            "source": source,
            "location": posting.location,
            "remote": posting.remote,
            "department": posting.department,
            "employment_type": posting.employment_type,
            "posted_at": posting.posted_at,
            "apply_url_state": posting.apply_url_state.value,
        }
        for posting in postings
    ]
    statement = insert(Job).values(rows)
    statement = statement.on_conflict_do_update(
        index_elements=[Job.domain, Job.external_id],
        set_={
            "company_name": statement.excluded.company_name,
            "title": statement.excluded.title,
            "url": statement.excluded.url,
            "source": statement.excluded.source,
            "location": statement.excluded.location,
            "remote": statement.excluded.remote,
            "department": statement.excluded.department,
            "employment_type": statement.excluded.employment_type,
            "posted_at": statement.excluded.posted_at,
            "apply_url_state": statement.excluded.apply_url_state,
            "last_seen_at": func.now(),
            # A role reappearing in its feed is open again, whatever a
            # previous run concluded.
            "closed_at": None,
        },
    )
    await db.execute(statement)


async def list_jobs(
    db: AsyncSession, *, search: Optional[str], page: int, page_size: int
) -> tuple[list[Job], int]:
    filters = []
    if search:
        pattern = _like_pattern(search)
        filters.append(
            Job.title.ilike(pattern, escape=_LIKE_ESCAPE)
            | Job.company_name.ilike(pattern, escape=_LIKE_ESCAPE)
        )

    total = await db.scalar(select(func.count()).select_from(Job).where(*filters))

    result = await db.execute(
        select(Job)
        .where(*filters)
        .order_by(Job.last_seen_at.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    return list(result.scalars().all()), total or 0
