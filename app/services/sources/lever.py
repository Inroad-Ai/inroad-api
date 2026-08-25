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
    parse_epoch_millis,
    sample_role_descriptions,
)


def _posting(job: dict[str, Any]) -> RolePosting:
    categories = job.get("categories") or {}
    workplace = job.get("workplaceType")
    return RolePosting(
        title=job["text"],
        url=job.get("hostedUrl"),
        external_id=job.get("id"),
        location=categories.get("location"),
        remote=workplace == "remote" if workplace else None,
        department=categories.get("department"),
        employment_type=categories.get("commitment"),
        # Lever dates are epoch milliseconds, not ISO strings.
        posted_at=parse_epoch_millis(job.get("createdAt")),
    )


class Lever:
    name = "lever"
    tier = SourceTier.ats
    capabilities = SourceCapabilities(per_role_url=PerRoleUrl.canonical)

    async def fetch(self, ctx: SourceContext) -> HiringResult | None:
        response = await ctx.client.get(settings.lever_api.format(slug=ctx.slug))
        if response.status_code != 200:
            return None
        body = response.json()
        if not isinstance(body, list):
            return None
        jobs = [p for p in body if p.get("text")]
        if not jobs:
            return None

        postings = most_recent_first([_posting(j) for j in jobs])[:MAX_POSTINGS]
        sample = postings[:SAMPLE_ROLES_LIMIT]
        jobs_by_id = {str(j["id"]): j for j in jobs if j.get("id") is not None}
        return HiringResult(
            is_hiring=True,
            open_roles=len(jobs),
            source=self.name,
            careers_url=f"https://jobs.lever.co/{ctx.slug}",
            sample_roles=[p.title for p in sample],
            sample_role_descriptions=sample_role_descriptions(
                sample, jobs_by_id, lambda j: j.get("descriptionPlain") or j.get("description")
            ),
            role_postings=postings,
        )


source = Lever()
