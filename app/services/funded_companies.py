"""Recently funded companies with an open role that fits the person
(inroad-docs proposals/hiring-intent-2026-11-07.md, 5a): sourcing's funding
index, read through the person's own fit rules (match_fit) and match score.
A funded company with no fitting open role is not shown: money alone does
not say the company hires people like this one."""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.db import companies as companies_db
from app.schemas.funded import FundedCompanyOut, FundedRoleOut, FundingSourceOut, RecentlyFundedOut
from app.schemas.sourcing import SourcingDiscoveredPosting, SourcingFundingRound
from app.services import match_fit, match_ratings, match_score, role_fit
from app.services.companies import role_match
from app.services.profile import find_snapshot
from app.services.sourcing_client import SourcingClient, SourcingError

logger = logging.getLogger(__name__)

LOOKBACK = timedelta(days=365)
MAX_ROUNDS_READ = 100
MAX_SHOWN = 12
_CLOSED_STAGES = {"rejected", "closed"}


async def recently_funded(
    db: AsyncSession,
    *,
    user_id: UUID,
    goal_id: UUID,
    client_factory: Callable[[], SourcingClient] = SourcingClient.from_settings,
) -> RecentlyFundedOut:
    profile = await find_snapshot(db, user_id=user_id)
    if profile is None:
        return RecentlyFundedOut()
    try:
        client = client_factory()
    except SourcingError:  # sourcing not configured here
        return RecentlyFundedOut(available=False)
    try:
        rounds = await client.list_funding_rounds(
            since=datetime.now(UTC).date() - LOOKBACK, limit=MAX_ROUNDS_READ
        )
    except SourcingError as exc:
        logger.warning("funded.unavailable", extra={"extra_fields": {"error": type(exc).__name__}})
        return RecentlyFundedOut(available=False)
    finally:
        await client.aclose()

    taught = await match_ratings.taught(db, user_id=user_id, goal_id=goal_id)
    mine = await companies_db.ids_by_domain(db, user_id=user_id, goal_id=goal_id)
    who = match_score.person(profile)
    items: list[tuple[FundedCompanyOut, int]] = []
    for funding in rounds.items:
        known = mine.get(funding.domain)
        if known and (known[1] in _CLOSED_STAGES or taught.passed_on(known[0])):
            continue
        found = _best_role(profile, who, funding.open_roles)
        if found is None:
            continue
        role, score, count = found
        items.append((_company(funding, role, count, known[0] if known else None), score))
    # Newest money first; between rounds of a day, the better fit.
    items.sort(key=lambda pair: (pair[0].announced_on, pair[1]), reverse=True)
    return RecentlyFundedOut(items=[item for item, _ in items[:MAX_SHOWN]])


def _best_role(
    profile: match_fit.ProfileSnapshot,
    who: match_score.Person,
    postings: list[SourcingDiscoveredPosting],
) -> tuple[FundedRoleOut, int, int] | None:
    fitting: list[tuple[SourcingDiscoveredPosting, str]] = []
    for posting in postings:
        if role_fit.is_old(posting):
            continue
        verdict = match_fit.fit(profile, posting)
        if verdict.ok:
            fitting.append((posting, verdict.reason))
    if not fitting:
        return None
    scored = [
        (
            match_score.score_role(
                who, title=posting.title, skills=posting.skills, posted_at=posting.posted_at
            ),
            posting,
            reason,
        )
        for posting, reason in fitting
    ]
    best, posting, reason = max(scored, key=lambda entry: entry[0].score)
    role = FundedRoleOut(
        title=posting.title, url=posting.url, fit_reason=reason, match=role_match(best)
    )
    return role, best.score, len(fitting)


def _company(
    funding: SourcingFundingRound, role: FundedRoleOut, count: int, company_id: UUID | None
) -> FundedCompanyOut:
    return FundedCompanyOut(
        domain=funding.domain,
        company_name=funding.company_name,
        stage=funding.stage,
        amount_usd=funding.amount_usd,
        announced_on=funding.announced_on,
        sources=[
            FundingSourceOut(provider=s.provider, url=s.url, title=s.title) for s in funding.sources
        ],
        best_role=role,
        fitting_roles=count,
        company_id=company_id,
        backed_by=funding.backed_by,
    )
