"""Investors listing a company (services/company_backers.py), from sourcing
behind httpx.MockTransport. A label: sourcing down means no label, not an error."""

from __future__ import annotations

import asyncio
import json

import httpx

from app.services import company_backers
from app.services import sourcing_client as sc


def factory(handler):  # type: ignore[no-untyped-def]
    async def tokens(*, audience: str, scope: str) -> str:
        return "t"

    async def no_sleep(_: float) -> None:
        return None

    return lambda: sc.SourcingClient(
        "http://127.0.0.1:8001",
        tokens,
        http=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        sleep=no_sleep,
        max_attempts=1,
    )


async def test_the_investors_listing_the_company_are_named():
    seen: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        body = {
            "items": [
                {
                    "domain": "bykea.com",
                    "backers": [
                        {"slug": "sarmayacar", "name": "Sarmayacar",
                         "portfolio_url": "https://www.sarmayacar.com/portfolio"}
                    ],
                }
            ]
        }  # fmt: skip
        return httpx.Response(200, content=json.dumps(body))

    found = await company_backers.for_domain("bykea.com", client_factory=factory(handle))
    assert [(b.name, b.portfolio_url) for b in found] == [
        ("Sarmayacar", "https://www.sarmayacar.com/portfolio")
    ]
    assert "/v1/company-backers?domain=bykea.com" in seen[0]


async def test_sourcing_down_means_no_label():
    found = await company_backers.for_domain(
        "bykea.com", client_factory=factory(lambda request: httpx.Response(503))
    )
    assert found == []


async def test_sourcing_not_configured_means_no_label(monkeypatch):
    def not_configured() -> sc.SourcingClient:
        raise sc.SourcingNotConfigured("INROAD_SOURCING_BASE_URL is not set")

    assert await company_backers.for_domain("bykea.com", client_factory=not_configured) == []


async def test_a_slow_sourcing_does_not_hold_the_page(monkeypatch):
    monkeypatch.setattr(company_backers, "TIMEOUT_SECONDS", 0.01)

    class Slow:
        async def company_backers(self, domains):
            await asyncio.Event().wait()

        async def aclose(self) -> None:
            return None

    assert await company_backers.for_domain("bykea.com", client_factory=Slow) == []
