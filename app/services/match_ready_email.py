"""One email when a person's first scan has researched companies for them:
the moment the product has something to show. Never sent again for later
scans, and never allowed to fail the scan."""

from __future__ import annotations

import logging
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.settings import settings
from app.db import companies as companies_db
from app.db import pipeline_run as pipeline_run_db
from app.db import users as users_db
from app.services import email as email_service

logger = logging.getLogger(__name__)

_KIND = "company_match"
MAX_LISTED = 3


def build_body(domains: list[str], link: str) -> str:
    listed = "\n".join(f"  - {domain}" for domain in domains[:MAX_LISTED])
    return (
        "Your first companies are ready on Introlee. Each one fits your profile and "
        "comes with its research: the company, who to contact and recent news.\n\n"
        f"{listed}\n\n"
        f"See them and reach out: {link}\n"
    )


async def send_if_first(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, run_id: UUID, ready: list[UUID]
) -> bool:
    """`ready` is the companies this scan researched. True when an email went."""
    if not settings.match_ready_email_enabled or not ready:
        return False
    try:
        earlier = await pipeline_run_db.latest_run_id_with_matches(
            db, user_id=user_id, goal_id=goal_id, kind=_KIND, excluding=run_id
        )
        if earlier is not None:
            return False  # not their first scan
        user = await users_db.get_user_by_id(db, user_id=user_id)
        if user is None or not user.email_verified:
            return False
        domains = []
        for company_id in ready:
            company = await companies_db.get_company(
                db, user_id=user_id, company_id=company_id, goal_id=goal_id
            )
            if company is not None:
                domains.append(company.domain)
        if not domains:
            return False
        await email_service.send_email(
            to=user.email,
            subject="Your first companies are ready",
            body=build_body(domains, f"{settings.app_url.rstrip('/')}/companies"),
        )
        return True
    except Exception:  # noqa: BLE001 - an email must never fail the scan
        logger.warning("first-match email failed for user %s", user_id, exc_info=True)
        return False
