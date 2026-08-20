from __future__ import annotations

from typing import Optional

from app.core.config import settings
from app.schemas.dossier import HiringResult, RolePosting
from app.services.sources.base import (
    PerRoleUrl,
    SourceCapabilities,
    SourceContext,
    SourceTier,
)

_SAMPLE_LIMIT = 5


class Ashby:
    name = "ashby"
    tier = SourceTier.ats
    # Ashby builds jobUrl from a pattern and returns it whether or not the
    # org serves a hosted board, so these links need checking before use.
    capabilities = SourceCapabilities(per_role_url=PerRoleUrl.templated)

    async def fetch(self, ctx: SourceContext) -> Optional[HiringResult]:
        response = await ctx.client.get(settings.ashby_api.format(slug=ctx.slug))
        if response.status_code != 200:
            return None
        jobs = response.json().get("jobs") or []
        if not jobs:
            return None
        return HiringResult(
            is_hiring=True,
            open_roles=len(jobs),
            source=self.name,
            careers_url=f"https://jobs.ashbyhq.com/{ctx.slug}",
            sample_roles=[j.get("title", "") for j in jobs[:_SAMPLE_LIMIT] if j.get("title")],
            role_postings=[
                RolePosting(title=j["title"], url=j.get("jobUrl"))
                for j in jobs[:_SAMPLE_LIMIT]
                if j.get("title")
            ],
        )


source = Ashby()
