"""Industries close to one the person cares about (their goal), worked out
from our own copy: companies the two share first, then words their names and
parts share. Nothing about an industry is written here."""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from app.pipelines.industry_explore.db import industries as industries_db
from app.pipelines.industry_explore.models.industry import Industry
from app.pipelines.industry_explore.schemas.explore import RelatedIndustry, RelatedList
from app.pipelines.industry_explore.services.ask import words

SHOWN = 6


def _words(industry: Industry) -> set[str]:
    found = words(industry.name) | words(industry.blurb)
    for sub in industry.sub_industries:
        found |= words(str(sub.get("name", "")))
    return found


def ranked(goal: Industry, others: list[Industry], shared: dict[str, int]) -> list[RelatedIndustry]:
    mine = _words(goal)
    scored: list[tuple[int, int, Industry, str]] = []
    for other in others:
        if other.slug == goal.slug:
            continue
        both = shared.get(other.slug, 0)
        common = sorted(mine & _words(other))
        if not both and not common:
            continue
        why = (
            f"{both} {'company' if both == 1 else 'companies'} in both"
            if both
            else f"Also about {', '.join(common[:2])}"
        )
        scored.append((both, len(common), other, why))
    scored.sort(key=lambda s: (-s[0], -s[1], s[2].name))
    return [
        RelatedIndustry(slug=o.slug, name=o.name, blurb=o.blurb, why=why)
        for _, _, o, why in scored[:SHOWN]
    ]


async def related(db: AsyncSession, slug: str) -> RelatedList | None:
    goal = await industries_db.industry(db, slug)
    if goal is None:
        return None
    others = await industries_db.all_industries(db)
    shared = await industries_db.shared_companies(db, slug)
    return RelatedList(industries=ranked(goal, others, shared))
