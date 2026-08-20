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


class Greenhouse:
    name = "greenhouse"
    tier = SourceTier.ats
    capabilities = SourceCapabilities(per_role_url=PerRoleUrl.canonical)

    async def fetch(self, ctx: SourceContext) -> Optional[HiringResult]:
        response = await ctx.client.get(settings.greenhouse_api.format(slug=ctx.slug))
        if response.status_code != 200:
            return None
        jobs = response.json().get("jobs") or []
        if not jobs:
            return None
        return HiringResult(
            is_hiring=True,
            open_roles=len(jobs),
            source=self.name,
            careers_url=f"https://boards.greenhouse.io/{ctx.slug}",
            sample_roles=[j.get("title", "") for j in jobs[:_SAMPLE_LIMIT] if j.get("title")],
            role_postings=[
                RolePosting(title=j["title"], url=j.get("absolute_url"))
                for j in jobs[:_SAMPLE_LIMIT]
                if j.get("title")
            ],
        )


source = Greenhouse()
