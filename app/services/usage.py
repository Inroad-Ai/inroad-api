"""How much of the limits a person has used, read without counting a use."""

from __future__ import annotations

from uuid import UUID

from app.core import rate_limit
from app.core.rate_limit_policies import (
    ASK_PER_USER,
    FOUNDER_RUN_PER_USER,
    MATCH_PER_USER,
    MEET_PEOPLE_RUN_PER_USER,
    OUTREACH_DRAFT_PER_USER,
    RESEARCH_PER_USER,
)
from app.schemas.work import UsageItem, UsageOut

_SHOWN = {
    "job_searches": MATCH_PER_USER,
    "company_research": RESEARCH_PER_USER,
    "drafts": OUTREACH_DRAFT_PER_USER,
    "ask": ASK_PER_USER,
    "customer_searches": FOUNDER_RUN_PER_USER,
    "people_searches": MEET_PEOPLE_RUN_PER_USER,
}


async def read(*, user_id: UUID) -> UsageOut:
    spent = await rate_limit.used(list(_SHOWN.values()), str(user_id))
    return UsageOut(
        items=[
            UsageItem(
                key=key,
                # A refused try is counted too; the page never shows 6 of 5.
                used=min(hits, limit.limit),
                limit=limit.limit,
                period="day" if limit.window_seconds >= 24 * 3600 else "hour",
                resets_in=resets_in if hits else 0,
            )
            for (key, limit), (hits, resets_in) in zip(_SHOWN.items(), spent, strict=True)
        ]
    )
