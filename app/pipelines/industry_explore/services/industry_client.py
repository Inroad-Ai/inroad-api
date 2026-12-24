"""Explore's calls to inroad-sourcing, on the shared client, so signing,
timeouts, retries and error handling stay in one place. Public data only:
no user id ever crosses."""

from __future__ import annotations

from urllib.parse import quote

from app.pipelines.industry_explore.schemas.sourcing import (
    IndustryDetail,
    IndustryVersionList,
    SourcingIndustryRequest,
    SourcingIndustryStatus,
)
from app.services.sourcing_client import (
    SCOPE_RESEARCH_COLLECT,
    SCOPE_SIGNALS_READ,
    SourcingClient,
    SourcingProtocolError,
)


class IndustryClient(SourcingClient):
    async def list_versions(self) -> IndustryVersionList:
        """The newest published version of every industry."""
        response = await self._send(
            "GET", "/v1/industries", scope=SCOPE_SIGNALS_READ, expected=(200,)
        )
        return self._parse(response, IndustryVersionList, "industry list")

    async def get_industry(self, slug: str) -> IndustryDetail:
        """SourcingRunNotFound when nothing is published for `slug`."""
        response = await self._send(
            "GET",
            f"/v1/industries/{quote(slug, safe='')}",
            scope=SCOPE_SIGNALS_READ,
            expected=(200,),
        )
        detail = self._parse(response, IndustryDetail, "industry")
        if detail.slug != slug or detail.package.slug != slug:
            raise SourcingProtocolError("response names a different industry")
        return detail

    async def request_industry(
        self, words: str, *, allow_new: bool, location: str | None = None
    ) -> SourcingIndustryRequest:
        """Only the typed words and area cross, never who typed them."""
        response = await self._send(
            "POST",
            "/v1/industries/requests",
            scope=SCOPE_RESEARCH_COLLECT,
            json={"words": words, "allow_new": allow_new, "location": location},
            expected=(200,),
        )
        return self._parse(response, SourcingIndustryRequest, "industry request")

    async def industry_status(self, slug: str) -> SourcingIndustryStatus:
        response = await self._send(
            "GET",
            f"/v1/industries/{quote(slug, safe='')}/status",
            scope=SCOPE_SIGNALS_READ,
            expected=(200,),
        )
        status = self._parse(response, SourcingIndustryStatus, "industry status")
        if status.slug != slug:
            raise SourcingProtocolError("response names a different industry")
        return status
