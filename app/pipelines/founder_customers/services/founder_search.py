"""The founder search's calls to inroad-sourcing: send the product brief,
wait for its competitors and customers, and turn the answer into the result
this service stores and returns."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any
from uuid import UUID

from app.core.settings import settings
from app.pipelines.founder_customers.core.errors import (
    FounderSearchFailed,
    FounderSearchUnavailable,
)
from app.pipelines.founder_customers.schemas.founder import (
    Competitor,
    Contact,
    Customer,
    FounderProfile,
    FounderResultBody,
    FoundWith,
    Investor,
    Removed,
    RunStats,
)
from app.pipelines.founder_customers.schemas.sourcing import (
    SourcingAlreadyFound,
    SourcingAsk,
    SourcingCustomerSearch,
    SourcingCustomerSearchRequest,
    SourcingFoundCustomer,
)
from app.pipelines.founder_customers.services.search_client import CustomerSearchClient
from app.services.sourcing_client import SourcingError, SourcingNotConfigured

logger = logging.getLogger(__name__)


def open_client() -> CustomerSearchClient:
    try:
        return CustomerSearchClient.from_settings()
    except SourcingNotConfigured:
        raise FounderSearchUnavailable() from None


def search_request(
    profile: FounderProfile,
    *,
    run_id: UUID,
    already_found: SourcingAlreadyFound | None = None,
    ask: SourcingAsk | None = None,
) -> SourcingCustomerSearchRequest:
    """The run id is sourcing's idempotency key, so a retried job finds the
    same search instead of starting a second one."""
    return SourcingCustomerSearchRequest(
        request_id=str(run_id),
        product=profile.product,
        customer_types=profile.customer_types,
        where=profile.where,
        exclude=profile.exclude,
        already_found=already_found or SourcingAlreadyFound(),
        **dict(ask or SourcingAsk()),
    )


async def start_search(
    client: CustomerSearchClient,
    profile: FounderProfile,
    *,
    run_id: UUID,
    already_found: SourcingAlreadyFound | None = None,
    ask: SourcingAsk | None = None,
) -> SourcingCustomerSearch:
    return await client.submit_customer_search(
        search_request(profile, run_id=run_id, already_found=already_found, ask=ask)
    )


async def cancel(client: CustomerSearchClient, search_id: UUID) -> bool:
    """False when sourcing could not be told, such as an older version of it;
    its search then runs to its end and nothing reads it."""
    try:
        await client.cancel_customer_search(search_id)
    except SourcingError as exc:
        logger.warning("customer search not cancelled: %s", type(exc).__name__)
        return False
    return True


async def wait_for_search(
    client: CustomerSearchClient,
    search: SourcingCustomerSearch,
    on_progress: Callable[[list[dict[str, Any]]], Awaitable[None]] | None = None,
    on_customers: Callable[[list[Customer]], Awaitable[None]] | None = None,
    on_read: Callable[[], Awaitable[None]] | None = None,
    on_market: Callable[[list[Competitor], list[Investor]], Awaitable[None]] | None = None,
) -> SourcingCustomerSearch:
    """While the search runs, sourcing's `customers` are the ones found so far,
    and `on_customers` gets them on each read; the final list comes back.
    `on_market` gets the competitors and investors the same way, once there are any.
    `on_read` runs before anything else on each read and may raise to give up."""

    shown = False

    async def relay(read: SourcingCustomerSearch) -> None:
        nonlocal shown
        if on_read is not None:
            await on_read()
        if on_progress is not None and read.progress:
            await on_progress(read.progress)
        if read.is_terminal:
            return
        if on_market is not None and (read.competitors or read.investors):
            await on_market(read.competitors, read.investors)
        if on_customers is None:
            return
        # An empty list after a shown one means every early row was dropped:
        # pass it on so the founder stops seeing them.
        if read.customers or shown:
            shown = bool(read.customers)
            await on_customers(customers_of(read))

    if not search.is_terminal:
        search = await client.wait_for_customer_search(
            search.id, timeout=settings.sourcing_customer_search_timeout_seconds, on_read=relay
        )
    if search.status.value == "failed":
        error = search.error
        raise FounderSearchFailed(
            error.code if error else "unknown", error.message if error else ""
        )
    return search


def _customer(found: SourcingFoundCustomer) -> Customer:
    return Customer(
        kind=found.kind,
        name=found.name,
        url=found.url,
        customer_type=found.customer_type,
        why=found.why,
        rank=found.rank,
        proof=found.proof,
        checking=found.checking,
        checked=found.checked,
        rules=found.rules,
        found_by=found.found_by,
        found_with=[FoundWith(source=w.source, query=w.query) for w in found.found_with],
        address=found.address,
        phone=found.phone,
        staff=found.staff,
        funding=found.funding,
        tags=found.tags,
        contact=Contact(
            route=found.contact.route,
            person=found.contact.person,
            link=found.contact.link,
            buyer_id=found.contact.buyer_id,
            people_found=found.contact.people_found,
        ),
    )


def customers_of(search: SourcingCustomerSearch) -> list[Customer]:
    return [_customer(found) for found in search.customers]


def best(customers: list[Customer], limit: int | None) -> list[Customer]:
    """The `limit` highest ranked, or all of them."""
    if limit is None or len(customers) <= limit:
        return customers
    return sorted(customers, key=lambda customer: customer.rank)[:limit]


def _seconds(started: datetime | None, finished: datetime | None) -> int | None:
    if started is None or finished is None:
        return None
    return round((finished - started).total_seconds())


def to_result(search: SourcingCustomerSearch) -> FounderResultBody:
    usage = search.usage or {}
    return FounderResultBody(
        competitors=search.competitors,
        investors=search.investors,
        # Only decided companies are ever saved.
        customers=[c for c in customers_of(search) if not c.checking],
        stats=RunStats(
            candidates=search.candidates_seen,
            removed=Removed(
                **{k: v for k, v in search.removed.items() if k in Removed.model_fields}
            ),
            seconds=_seconds(search.started_at, search.completed_at),
            olostep_credits=int(usage.get("olostep_credits", 0)),
            llm_calls=int(usage.get("llm_calls", 0)),
        ),
        notes=search.notes,
    )
