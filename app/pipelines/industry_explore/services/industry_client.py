"""Explore's calls to inroad-sourcing, on the shared client, so signing,
timeouts, retries and error handling stay in one place. Public data only:
no user id ever crosses."""

from __future__ import annotations

from urllib.parse import quote

from app.pipelines.industry_explore.schemas.sourcing import IndustryDetail, IndustryVersionList
from app.services.sourcing_client import SCOPE_SIGNALS_READ, SourcingClient, SourcingProtocolError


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
