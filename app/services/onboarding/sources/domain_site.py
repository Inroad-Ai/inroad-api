from __future__ import annotations

import logging

from app.schemas.onboarding import FoundRow
from app.services.sourcing_client import SourcingClient, SourcingError
from app.utils.domain import is_valid_domain, normalize_domain

logger = logging.getLogger(__name__)

SOURCE_NAME = "Your company's website"

FREE_MAIL_DOMAINS = frozenset(
    {
        "gmail.com",
        "googlemail.com",
        "outlook.com",
        "hotmail.com",
        "live.com",
        "msn.com",
        "yahoo.com",
        "ymail.com",
        "icloud.com",
        "me.com",
        "mac.com",
        "aol.com",
        "proton.me",
        "protonmail.com",
        "pm.me",
        "gmx.com",
        "gmx.net",
        "zoho.com",
        "mail.com",
        "yandex.com",
        "fastmail.com",
        "hey.com",
    }
)


def work_domain(email: str) -> str | None:
    """The domain after the @, unless it is a mailbox provider rather than an employer."""
    domain = normalize_domain(email.rpartition("@")[2])
    if not is_valid_domain(domain) or domain in FREE_MAIL_DOMAINS:
        return None
    return domain


async def read(client: SourcingClient, domain: str) -> list[FoundRow]:
    """The company name from its own homepage. Only the domain is sent, never
    the address or anything about the person."""
    try:
        profile = await client.company_profile(domain)
    except SourcingError as exc:
        logger.info("onboarding lookup: company site gave nothing (%s)", type(exc).__name__)
        return []
    if not profile.name:
        return []
    return [
        FoundRow(
            key="company",
            value=profile.name,
            source="public",
            source_name=SOURCE_NAME,
            source_url=profile.site_url,
            read_at=profile.read_at,
        )
    ]
