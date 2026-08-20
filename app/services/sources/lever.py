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


class Lever:
    name = "lever"
    tier = SourceTier.ats
    capabilities = SourceCapabilities(per_role_url=PerRoleUrl.canonical)

    async def fetch(self, ctx: SourceContext) -> Optional[HiringResult]:
        response = await ctx.client.get(settings.lever_api.format(slug=ctx.slug))
        if response.status_code != 200:
            return None
        postings = response.json()
        if not isinstance(postings, list) or not postings:
            return None
        return HiringResult(
            is_hiring=True,
            open_roles=len(postings),
            source=self.name,
            careers_url=f"https://jobs.lever.co/{ctx.slug}",
            sample_roles=[p.get("text", "") for p in postings[:_SAMPLE_LIMIT] if p.get("text")],
            role_postings=[
                RolePosting(title=p["text"], url=p.get("hostedUrl"))
                for p in postings[:_SAMPLE_LIMIT]
                if p.get("text")
            ],
        )


source = Lever()
