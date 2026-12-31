"""The home page facts of the companies a search found: one plain request each,
no model and no paid service. A company whose page does not answer in time
keeps the facts it had."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Sequence
from dataclasses import dataclass

import httpx

from app.pipelines.founder_customers.schemas.facts import CompanyFacts, SiteLook
from app.pipelines.founder_customers.schemas.founder import Competitor, Customer
from app.pipelines.founder_customers.services.buyers import own_domain
from app.pipelines.founder_customers.services.page_facts import read_facts
from app.pipelines.founder_customers.services.page_fetch import FETCH_ERRORS, fetch
from app.utils.domain import homepage_url, normalize_domain
from app.utils.http_client import get_public_web_client

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class PagePolicy:
    max_companies: int = 40
    at_once: int = 8
    # The people are read back at the same time, so this rarely adds to the wait.
    total_seconds: float = 15.0


DEFAULT_PAGE_POLICY = PagePolicy()


async def _facts(client: httpx.AsyncClient, url: str) -> CompanyFacts | None:
    page = await fetch(client, url)
    if page.status >= 400 or "html" not in page.headers.get("content-type", "html"):
        return None
    return await asyncio.to_thread(read_facts, page.text, page.url)


async def look(website: str, client: httpx.AsyncClient | None = None) -> SiteLook:
    try:
        async with asyncio.timeout(DEFAULT_PAGE_POLICY.total_seconds):
            facts = await _facts(client or get_public_web_client(), website)
    except FETCH_ERRORS:
        facts = None
    return SiteLook(status="done" if facts else "unreachable", website=website, facts=facts)


async def read_companies(
    customers: Sequence[Customer],
    *,
    client: httpx.AsyncClient | None = None,
    policy: PagePolicy = DEFAULT_PAGE_POLICY,
) -> dict[int, CompanyFacts]:
    """Facts by the customer's position in the list."""
    return await _read(
        [
            (position, domain)
            for position, customer in enumerate(customers)
            if customer.facts is None and (domain := own_domain(customer)) is not None
        ],
        client,
        policy,
    )


async def read_competitors(
    competitors: Sequence[Competitor],
    *,
    client: httpx.AsyncClient | None = None,
    policy: PagePolicy = DEFAULT_PAGE_POLICY,
) -> list[Competitor]:
    facts = await _read(
        [
            (position, domain)
            for position, each in enumerate(competitors)
            if each.facts is None and (domain := normalize_domain(each.website))
        ],
        client,
        policy,
    )
    return [
        each.model_copy(update={"facts": facts[position]}) if position in facts else each
        for position, each in enumerate(competitors)
    ]


async def _read(
    sites: Sequence[tuple[int, str]], client: httpx.AsyncClient | None, policy: PagePolicy
) -> dict[int, CompanyFacts]:
    wanted = sites[: policy.max_companies]
    if not wanted:
        return {}
    client = client or get_public_web_client()
    gate = asyncio.Semaphore(policy.at_once)
    found: dict[int, CompanyFacts] = {}

    async def read(position: int, domain: str) -> None:
        async with gate:
            try:
                facts = await _facts(client, homepage_url(domain))
            except FETCH_ERRORS:
                return
            if facts is not None:
                found[position] = facts

    tasks = [asyncio.create_task(read(*item)) for item in wanted]
    try:
        await asyncio.wait(tasks, timeout=policy.total_seconds)
    finally:
        for task in tasks:
            task.cancel()
    for outcome in await asyncio.gather(*tasks, return_exceptions=True):
        if isinstance(outcome, Exception):
            logger.warning("founder company page failed: %s", type(outcome).__name__)
    return found
