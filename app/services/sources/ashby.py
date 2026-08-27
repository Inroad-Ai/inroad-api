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
    return RolePosting(
        title=job["title"],
        url=job.get("jobUrl"),
        external_id=job.get("id"),
        location=job.get("location"),
        remote=job.get("isRemote"),
        department=job.get("department"),
        employment_type=job.get("employmentType"),
        posted_at=parse_iso_datetime(job.get("publishedAt")),
    )


class Ashby:
    name = "ashby"
    tier = SourceTier.ats
    # Ashby builds jobUrl from a pattern and returns it whether or not the
    # org serves a hosted board, so these links need checking before use.
    capabilities = SourceCapabilities(per_role_url=PerRoleUrl.templated)

    async def fetch(self, ctx: SourceContext) -> HiringResult | None:
        response = await ctx.client.get(settings.ashby_api.format(slug=ctx.slug))
        if response.status_code != 200:
            return None
        # isListed false is a confidential posting the org is not publishing,
        # so it should not reach a public board.
        jobs = [
            j
            for j in (response.json().get("jobs") or [])
            if j.get("title") and j.get("isListed") is not False
        ]
        if not jobs:
            return None

        postings = most_recent_first([_posting(j) for j in jobs])[:MAX_POSTINGS]
        sample = postings[:SAMPLE_ROLES_LIMIT]
        jobs_by_id = {str(j["id"]): j for j in jobs if j.get("id") is not None}
        return HiringResult(
            is_hiring=True,
            open_roles=len(jobs),
            source=self.name,
            careers_url=f"https://jobs.ashbyhq.com/{ctx.slug}",
            sample_roles=[p.title for p in sample],
            sample_role_descriptions=sample_role_descriptions(
                sample, jobs_by_id, lambda j: j.get("descriptionHtml") or j.get("descriptionPlain")
            ),
            role_postings=postings,
        )


source = Ashby()
