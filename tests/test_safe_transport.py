"""PublicOnlyTransport, driven through a real httpx.AsyncClient with DNS and
sockets replaced: the resolver is a dict and every TCP connect lands on
httpcore's in-memory mock stream, so nothing here reaches the network."""

from __future__ import annotations

import socket

import httpcore
import httpx
import pytest

from app.services import homepage as homepage_service
from app.services import research
from app.utils import http_client
from app.utils.domain import is_valid_domain
from app.utils.safe_transport import (
    BlockedDestinationError,
    PublicOnlyNetworkBackend,
    PublicOnlyTransport,
    check_request_url,
)

pytestmark = pytest.mark.asyncio

PUBLIC = "93.184.216.34"
OK = [b"HTTP/1.1 200 OK\r\n", b"Content-Length: 2\r\n", b"\r\n", b"ok"]


def redirect_to(location: str) -> list[bytes]:
    return [
        b"HTTP/1.1 302 Found\r\n",
        f"Location: {location}\r\n".encode(),
        b"Content-Length: 0\r\n",
        b"\r\n",
    ]


class FakeNetwork:
    """DNS answers per hostname (a list of answers per lookup, consumed in
    order, to model a rebinding resolver) and canned responses per dial."""

    def __init__(self, dns: dict[str, list[list[str]]], responses: list[list[bytes]]):
        self.dns = {host: list(answers) for host, answers in dns.items()}
        self.responses = list(responses)
        self.lookups: list[str] = []
        self.dialed: list[tuple[str, int]] = []

    async def resolve(self, host: str, port: int) -> list[str]:
        self.lookups.append(host)
        answers = self.dns.get(host)
        if not answers:
            raise socket.gaierror(socket.EAI_NONAME, "not found")
        return answers.pop(0) if len(answers) > 1 else answers[0]

    async def connect(self, ip, port, timeout, local_address):
        self.dialed.append((ip, port))
        return await httpcore.AsyncMockBackend(self.responses.pop(0)).connect_tcp(ip, port)

    def client(self) -> httpx.AsyncClient:
        backend = PublicOnlyNetworkBackend(resolver=self.resolve, connector=self.connect)
        return httpx.AsyncClient(
            transport=PublicOnlyTransport(network_backend=backend),
            follow_redirects=True,
            trust_env=False,
        )


async def test_a_public_host_is_fetched_over_the_address_that_was_checked():
    net = FakeNetwork({"acme.com": [[PUBLIC]]}, [OK])
    async with net.client() as client:
        response = await client.get("https://acme.com/")

    assert response.text == "ok"
    assert net.dialed == [(PUBLIC, 443)]


@pytest.mark.parametrize(
    "answer",
    [
        "127.0.0.1",
        "10.1.2.3",
        "172.16.0.1",
        "192.168.1.1",
        "169.254.169.254",
        "100.64.0.1",
        "0.0.0.0",
        "224.0.0.1",
        "240.0.0.1",
        "::1",
        "fd00:ec2::254",
        "fe80::1",
        "::ffff:127.0.0.1",
        "2002:7f00:1::",
        "ff02::1",
    ],
)
async def test_a_name_resolving_to_a_non_public_address_is_never_dialed(answer):
    net = FakeNetwork({"acme.com": [[answer]]}, [OK])
    async with net.client() as client:
        with pytest.raises(BlockedDestinationError):
            await client.get("https://acme.com/")

    assert net.dialed == []


async def test_one_internal_answer_among_public_ones_blocks_the_whole_name():
    net = FakeNetwork({"acme.com": [[PUBLIC, "10.0.0.5"]]}, [OK])
    async with net.client() as client:
        with pytest.raises(BlockedDestinationError):
            await client.get("https://acme.com/")

    assert net.dialed == []


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/",
        "http://169.254.169.254/latest/meta-data/",
        "http://[::1]/",
        "https://93.184.216.34/",
        "http://acme.com:6379/",
        "https://acme.com:8443/",
        "http://user:pass@acme.com/",
    ],
)
async def test_unsafe_urls_are_refused_before_any_lookup(url):
    net = FakeNetwork({"acme.com": [[PUBLIC]]}, [OK])
    async with net.client() as client:
        with pytest.raises(BlockedDestinationError):
            await client.get(url)

    assert net.lookups == []
    assert net.dialed == []


async def test_only_http_and_https_are_allowed():
    with pytest.raises(BlockedDestinationError):
        check_request_url(httpx.URL("ftp://acme.com/"))
    check_request_url(httpx.URL("http://acme.com/"))
    check_request_url(httpx.URL("https://acme.com:443/careers"))


async def test_a_redirect_to_an_internal_name_is_blocked_at_the_hop():
    net = FakeNetwork(
        {"acme.com": [[PUBLIC]], "internal.acme.com": [["10.0.0.5"]]},
        [redirect_to("http://internal.acme.com/admin"), OK],
    )
    async with net.client() as client:
        with pytest.raises(BlockedDestinationError):
            await client.get("https://acme.com/")

    assert net.dialed == [(PUBLIC, 443)]


async def test_a_redirect_to_a_metadata_ip_is_blocked_at_the_hop():
    net = FakeNetwork({"acme.com": [[PUBLIC]]}, [redirect_to("http://169.254.169.254/"), OK])
    async with net.client() as client:
        with pytest.raises(BlockedDestinationError):
            await client.get("https://acme.com/")

    assert net.dialed == [(PUBLIC, 443)]


async def test_a_redirect_to_another_public_host_is_followed():
    net = FakeNetwork(
        {"acme.com": [[PUBLIC]], "www.acme.com": [["93.184.216.35"]]},
        [redirect_to("https://www.acme.com/"), OK],
    )
    async with net.client() as client:
        response = await client.get("https://acme.com/")

    assert response.text == "ok"
    assert net.dialed == [(PUBLIC, 443), ("93.184.216.35", 443)]


async def test_a_rebinding_answer_on_a_later_connection_is_still_checked():
    net = FakeNetwork({"acme.com": [[PUBLIC], ["127.0.0.1"]]}, [OK, OK])
    async with net.client() as client:
        assert (await client.get("http://acme.com/")).text == "ok"
    async with net.client() as client:
        with pytest.raises(BlockedDestinationError):
            await client.get("http://acme.com/")

    assert net.dialed == [(PUBLIC, 80)]


async def test_a_failed_lookup_is_an_ordinary_connect_error():
    net = FakeNetwork({}, [OK])
    async with net.client() as client:
        with pytest.raises(httpx.ConnectError):
            await client.get("https://nowhere.example/")


async def test_the_public_web_client_ignores_environment_proxies(monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:3128")
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:3128")
    client = http_client.create_public_web_client()
    try:
        assert client.trust_env is False
        assert isinstance(client._transport, PublicOnlyTransport)
        assert client._mounts == {}
    finally:
        await client.aclose()


async def test_ip_literals_are_not_researchable_domains():
    assert not is_valid_domain("127.0.0.1")
    assert not is_valid_domain("169.254.169.254")
    assert not is_valid_domain("8.8.8.8")
    assert is_valid_domain("stripe.com")
    assert is_valid_domain("acme.co.uk")


async def test_homepage_fetches_default_to_the_guarded_client(monkeypatch):
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200, html="<title>Acme</title>")

    guarded = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(homepage_service, "get_public_web_client", lambda: guarded)

    result = await homepage_service.fetch_homepage("acme.com")

    assert result.title == "Acme"
    assert seen == ["https://acme.com/"]


async def test_research_hands_the_guarded_client_to_company_page_steps(monkeypatch):
    sentinel = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200)))
    monkeypatch.setattr(research, "get_public_web_client", lambda: sentinel)
    received: list[httpx.AsyncClient] = []

    async def none(domain, client=None):
        return None

    async def people(domain, hint, provider, client, homepage=None):
        received.append(client)
        from app.schemas.dossier import PeopleResult

        return PeopleResult()

    from app.core.llm.base import BaseLLMProvider

    class NoProfile(BaseLLMProvider):
        async def generate_structured(self, prompt, schema):
            raise RuntimeError("unused")

    monkeypatch.setattr(research, "fetch_homepage", none)
    monkeypatch.setattr(research, "fetch_news", none)
    monkeypatch.setattr(research, "check_hiring", none)
    monkeypatch.setattr(research, "find_company_people", people)

    await research.run_research("acme.com", provider=NoProfile(), use_cache=False)

    assert received == [sentinel]
