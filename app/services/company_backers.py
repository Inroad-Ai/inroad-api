"""Which investors list a company on their own portfolio pages, from
inroad-sourcing (proposals/investor-portfolios-2026-11-14.md). A label only:
it never changes a match score. Best effort: the company page loads without
it when sourcing is down."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable

from app.schemas.company import BackerOut
from app.services.sourcing_client import SourcingClient, SourcingError

logger = logging.getLogger(__name__)

# The client's own retries can take half a minute. The page does not wait that long for a label.
TIMEOUT_SECONDS = 3.0


async def for_domain(
    domain: str, *, client_factory: Callable[[], SourcingClient] = SourcingClient.from_settings
) -> list[BackerOut]:
    try:
        client = client_factory()
    except SourcingError:  # sourcing not configured here: no label
        return []
    try:
        found = await asyncio.wait_for(client.company_backers([domain]), TIMEOUT_SECONDS)
    except (SourcingError, TimeoutError) as exc:
        logger.info("backers.unavailable", extra={"extra_fields": {"error": type(exc).__name__}})
        return []
    finally:
        await client.aclose()
    return [
        BackerOut(name=backer.name, portfolio_url=backer.portfolio_url)
        for item in found.items
        if item.domain == domain.lower()
        for backer in item.backers
    ]
