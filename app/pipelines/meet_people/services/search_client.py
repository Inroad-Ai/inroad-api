"""The people search's calls to inroad-sourcing, on the shared client, so
signing, timeouts, retries and error handling stay in one place."""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from typing import Any

from app.pipelines.meet_people.schemas.sourcing import (
    SourcingPeopleSearch,
    SourcingPeopleSearchRequest,
)
from app.services.sourcing_client import (
    POLL_INTERVAL_SECONDS,
    SCOPE_RESEARCH_COLLECT,
    SCOPE_RESEARCH_READ,
    SourcingClient,
    SourcingProtocolError,
)


class PeopleSearchClient(SourcingClient):
    async def submit(self, request: SourcingPeopleSearchRequest) -> SourcingPeopleSearch:
        """Safe to retry: the same request_id always names the same search."""
        response = await self._send(
            "POST",
            "/v1/people-searches",
            scope=SCOPE_RESEARCH_COLLECT,
            json=request.model_dump(mode="json", exclude_none=True),
            expected=(200, 202),
        )
        search = self._parse(response, SourcingPeopleSearch, "people search")
        if search.request_id != request.request_id:
            raise SourcingProtocolError("response names a different request_id")
        return search

    async def get(self, search_id: Any) -> SourcingPeopleSearch:
        response = await self._send(
            "GET",
            f"/v1/people-searches/{search_id}",
            scope=SCOPE_RESEARCH_READ,
            expected=(200,),
        )
        search = self._parse(response, SourcingPeopleSearch, "people search")
        if str(search.id) != str(search_id):
            raise SourcingProtocolError("response names a different search")
        return search

    async def cancel(self, search_id: Any) -> None:
        await self._send(
            "POST",
            f"/v1/people-searches/{search_id}/cancel",
            scope=SCOPE_RESEARCH_COLLECT,
            expected=(200, 202),
        )

    async def wait(
        self,
        search_id: Any,
        *,
        timeout: float,
        poll_interval: float = POLL_INTERVAL_SECONDS,
        clock: Callable[[], float] = time.monotonic,
        on_read: Callable[[SourcingPeopleSearch], Awaitable[None] | None] | None = None,
    ) -> SourcingPeopleSearch:
        return await self._poll(
            lambda: self.get(search_id),
            "people search",
            max_interval=poll_interval,
            timeout=timeout,
            clock=clock,
            on_read=on_read,
        )
