"""The customer search's calls to inroad-sourcing, on the shared client, so
signing, retries and error handling stay in one place."""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from uuid import UUID

from app.pipelines.founder_customers.schemas.product_read import (
    SourcingProductRead,
    SourcingProductReadRequest,
)
from app.pipelines.founder_customers.schemas.sourcing import (
    SourcingCustomerSearch,
    SourcingCustomerSearchRequest,
)
from app.services.sourcing_client import (
    POLL_INTERVAL_SECONDS,
    SCOPE_RESEARCH_COLLECT,
    SCOPE_RESEARCH_READ,
    SourcingClient,
    SourcingProtocolError,
)


class CustomerSearchClient(SourcingClient):
    async def submit_customer_search(
        self, request: SourcingCustomerSearchRequest
    ) -> SourcingCustomerSearch:
        """Safe to retry: the same request_id always names the same search."""
        response = await self._send(
            "POST",
            "/v1/customer-searches",
            scope=SCOPE_RESEARCH_COLLECT,
            json=request.model_dump(mode="json"),
            expected=(200, 202),
        )
        search = self._parse(response, SourcingCustomerSearch, "customer search")
        if search.request_id != request.request_id:
            raise SourcingProtocolError("response names a different request_id")
        return search

    async def get_customer_search(self, search_id: UUID) -> SourcingCustomerSearch:
        response = await self._send(
            "GET",
            f"/v1/customer-searches/{search_id}",
            scope=SCOPE_RESEARCH_READ,
            expected=(200,),
        )
        search = self._parse(response, SourcingCustomerSearch, "customer search")
        if search.id != search_id:
            raise SourcingProtocolError("response names a different search")
        return search

    async def cancel_customer_search(self, search_id: UUID) -> None:
        await self._send(
            "POST",
            f"/v1/customer-searches/{search_id}/cancel",
            scope=SCOPE_RESEARCH_COLLECT,
            expected=(200, 202),
        )

    async def wait_for_customer_search(
        self,
        search_id: UUID,
        *,
        poll_interval: float = POLL_INTERVAL_SECONDS,
        timeout: float,
        clock: Callable[[], float] = time.monotonic,
        on_read: Callable[[SourcingCustomerSearch], Awaitable[None] | None] | None = None,
    ) -> SourcingCustomerSearch:
        return await self._poll(
            lambda: self.get_customer_search(search_id),
            "customer search",
            max_interval=poll_interval,
            timeout=timeout,
            clock=clock,
            on_read=on_read,
        )

    async def submit_product_read(self, request: SourcingProductReadRequest) -> SourcingProductRead:
        """Safe to retry: the same request_id always names the same read."""
        response = await self._send(
            "POST",
            "/v1/product-reads",
            scope=SCOPE_RESEARCH_COLLECT,
            json=request.model_dump(mode="json"),
            expected=(200, 202),
        )
        read = self._parse(response, SourcingProductRead, "product read")
        if read.request_id != request.request_id:
            raise SourcingProtocolError("response names a different request_id")
        return read

    async def get_product_read(self, read_id: UUID) -> SourcingProductRead:
        response = await self._send(
            "GET", f"/v1/product-reads/{read_id}", scope=SCOPE_RESEARCH_READ, expected=(200,)
        )
        read = self._parse(response, SourcingProductRead, "product read")
        if read.id != read_id:
            raise SourcingProtocolError("response names a different read")
        return read

    async def wait_for_product_read(
        self,
        read_id: UUID,
        *,
        poll_interval: float = POLL_INTERVAL_SECONDS,
        timeout: float,
        clock: Callable[[], float] = time.monotonic,
    ) -> SourcingProductRead:
        return await self._poll(
            lambda: self.get_product_read(read_id),
            "product read",
            max_interval=poll_interval,
            timeout=timeout,
            clock=clock,
        )
