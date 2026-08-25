from __future__ import annotations

from typing import Any

from app.core.config import settings
from app.schemas.dossier import HiringResult, RolePosting
from app.services.sources.base import (
    MAX_POSTINGS,
    SAMPLE_ROLES_LIMIT,
    PerRoleUrl,
    SourceCapabilities,
    SourceContext,
    SourceTier,
    most_recent_first,
    parse_iso_datetime,
    sample_role_descriptions,
)


def _posting(job: dict[str, Any]) -> RolePosting:
    location = job.get("location") or {}
    return RolePosting(
        title=job["title"],
        url=job.get("absolute_url"),
        external_id=str(job["id"]) if job.get("id") is not None else None,
        location=location.get("name"),
        # Deliberately not updated_at, which moves on any edit: across
        # GitLab's 200 open roles updated_at reports a median age of 9 days
        # against first_published's 30.
        posted_at=parse_iso_datetime(job.get("first_published")),
    )


class Greenhouse:
    name = "greenhouse"
    tier = SourceTier.ats
    capabilities = SourceCapabilities(per_role_url=PerRoleUrl.canonical)

    async def fetch(self, ctx: SourceContext) -> HiringResult | None:
        response = await ctx.client.get(settings.greenhouse_api.format(slug=ctx.slug))
        if response.status_code != 200:
            return None
        jobs = [j for j in (response.json().get("jobs") or []) if j.get("title")]
        if not jobs:
            return None

        postings = most_recent_first([_posting(j) for j in jobs])[:MAX_POSTINGS]
        sample = postings[:SAMPLE_ROLES_LIMIT]
        jobs_by_id = {str(j["id"]): j for j in jobs if j.get("id") is not None}
        return HiringResult(
            is_hiring=True,
            company_name=jobs[0].get("company_name"),
            open_roles=len(jobs),
            source=self.name,
            careers_url=f"https://boards.greenhouse.io/{ctx.slug}",
            sample_roles=[p.title for p in sample],
            sample_role_descriptions=sample_role_descriptions(
                sample, jobs_by_id, lambda j: j.get("content")
            ),
            role_postings=postings,
        )


source = Greenhouse()
