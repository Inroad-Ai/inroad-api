"""Transport for URLs a company or a scraped page controls: homepages, team
and careers pages, apply links. Every request, redirect hops included, is
checked for scheme, port, embedded credentials and IP-literal hosts, and the
TCP connection is made to an address that was resolved and checked in the
same call, so a DNS answer cannot change between the check and the connect.

httpx.AsyncHTTPTransport does not accept a network backend, so this bridges
httpx to an httpcore pool directly, the same way inroad-sourcing's
SSRFSafeTransport does. TLS still verifies the original hostname: httpcore
passes it to start_tls independently of the address connect_tcp dialed."""

from __future__ import annotations

import contextlib
import ipaddress
import socket
import typing
from collections.abc import Awaitable, Callable

import anyio
import httpcore
import httpx
from httpcore import AsyncNetworkBackend, AsyncNetworkStream

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address
Resolver = Callable[[str, int], Awaitable[list[str]]]
Connector = Callable[[str, int, float | None, str | None], Awaitable[AsyncNetworkStream]]

_DEFAULT_PORTS = {"http": 80, "https": 443}


class BlockedDestinationError(httpx.TransportError):
    """An httpx error, so every caller that already treats a failed fetch as
    a recoverable miss handles a blocked one the same way."""


def is_public_address(ip: IPAddress) -> bool:
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            return is_public_address(ip.ipv4_mapped)
        # 6to4 and Teredo embed an IPv4 address the global check never sees.
        if ip.sixtofour is not None or ip.teredo is not None:
            return False
    return ip.is_global and not ip.is_multicast


def check_request_url(url: httpx.URL) -> None:
    if url.scheme not in _DEFAULT_PORTS:
        raise BlockedDestinationError(f"scheme {url.scheme!r} is not allowed")
    if url.userinfo:
        raise BlockedDestinationError("credentials in the URL are not allowed")
    if url.port is not None and url.port != _DEFAULT_PORTS[url.scheme]:
        raise BlockedDestinationError(f"port {url.port} is not allowed")
    if not url.host:
        raise BlockedDestinationError("URL has no host")
    with contextlib.suppress(ValueError):
        ipaddress.ip_address(url.host)
        raise BlockedDestinationError("IP address hosts are not allowed")


async def _system_resolve(host: str, port: int) -> list[str]:
    infos = await anyio.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return [str(info[4][0]) for info in infos if info[0] in (socket.AF_INET, socket.AF_INET6)]


async def _anyio_connect(
    ip: str, port: int, timeout: float | None, local_address: str | None
) -> AsyncNetworkStream:
    return await httpcore.AnyIOBackend().connect_tcp(
        ip, port, timeout=timeout, local_address=local_address
    )


async def resolve_public(host: str, port: int, resolver: Resolver) -> list[IPAddress]:
    """Every answer must be public: a name that resolves to one internal
    address among public ones is refused, not partly used."""
    try:
        answers = await resolver(host, port)
    except OSError as exc:
        raise httpcore.ConnectError("DNS resolution failed") from exc
    addresses: list[IPAddress] = []
    for answer in answers:
        ip = ipaddress.ip_address(answer.split("%", 1)[0])
        if ip not in addresses:
            addresses.append(ip)
    if not addresses:
        raise httpcore.ConnectError("DNS resolution returned no address")
    if not all(is_public_address(ip) for ip in addresses):
        raise BlockedDestinationError(f"{host} does not resolve to a public address")
    return addresses


class PublicOnlyNetworkBackend(AsyncNetworkBackend):
    def __init__(
        self, *, resolver: Resolver = _system_resolve, connector: Connector = _anyio_connect
    ) -> None:
        self._resolver = resolver
        self._connector = connector

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: typing.Iterable[typing.Any] | None = None,
    ) -> AsyncNetworkStream:
        addresses = await resolve_public(host, port, self._resolver)
        last_error: Exception | None = None
        for ip in addresses:
            try:
                return await self._connector(str(ip), port, timeout, local_address)
            except (httpcore.ConnectError, httpcore.ConnectTimeout) as exc:
                last_error = exc
        assert last_error is not None
        raise last_error

    async def connect_unix_socket(
        self,
        path: str,
        timeout: float | None = None,
        socket_options: typing.Iterable[typing.Any] | None = None,
    ) -> AsyncNetworkStream:
        raise BlockedDestinationError("unix sockets are not allowed")

    async def sleep(self, seconds: float) -> None:
        await anyio.sleep(seconds)


# httpx's own httpcore -> httpx exception map is private; this mirrors it
# with public classes only.
_EXC_MAP: dict[type[Exception], type[httpx.HTTPError]] = {
    httpcore.ConnectTimeout: httpx.ConnectTimeout,
    httpcore.ReadTimeout: httpx.ReadTimeout,
    httpcore.WriteTimeout: httpx.WriteTimeout,
    httpcore.PoolTimeout: httpx.PoolTimeout,
    httpcore.TimeoutException: httpx.TimeoutException,
    httpcore.ConnectError: httpx.ConnectError,
    httpcore.ReadError: httpx.ReadError,
    httpcore.WriteError: httpx.WriteError,
    httpcore.NetworkError: httpx.NetworkError,
    httpcore.ProxyError: httpx.ProxyError,
    httpcore.UnsupportedProtocol: httpx.UnsupportedProtocol,
    httpcore.RemoteProtocolError: httpx.RemoteProtocolError,
    httpcore.LocalProtocolError: httpx.LocalProtocolError,
    httpcore.ProtocolError: httpx.ProtocolError,
}


@contextlib.contextmanager
def _map_httpcore_exceptions(request: httpx.Request) -> typing.Iterator[None]:
    try:
        yield
    except Exception as exc:
        mapped = _EXC_MAP.get(type(exc))
        if mapped is None:
            raise
        raise mapped(str(exc), request=request) from exc


class PublicOnlyTransport(httpx.AsyncBaseTransport):
    def __init__(
        self,
        *,
        limits: httpx.Limits | None = None,
        network_backend: AsyncNetworkBackend | None = None,
    ) -> None:
        limits = limits or httpx.Limits()
        self._pool = httpcore.AsyncConnectionPool(
            ssl_context=httpcore.default_ssl_context(),
            network_backend=network_backend or PublicOnlyNetworkBackend(),
            max_connections=limits.max_connections,
            max_keepalive_connections=limits.max_keepalive_connections,
            keepalive_expiry=limits.keepalive_expiry,
            retries=0,
        )

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        check_request_url(request.url)
        assert isinstance(request.stream, typing.AsyncIterable)
        core_request = httpcore.Request(
            method=request.method,
            url=httpcore.URL(
                scheme=request.url.raw_scheme,
                host=request.url.raw_host,
                port=request.url.port,
                target=request.url.raw_path,
            ),
            headers=request.headers.raw,
            content=request.stream,
            extensions=request.extensions,
        )
        with _map_httpcore_exceptions(request):
            core_response = await self._pool.handle_async_request(core_request)
        assert isinstance(core_response.stream, typing.AsyncIterable)
        return httpx.Response(
            status_code=core_response.status,
            headers=core_response.headers,
            stream=_ResponseStream(core_response.stream, request),
            extensions=core_response.extensions,
        )

    async def aclose(self) -> None:
        await self._pool.aclose()


class _ResponseStream(httpx.AsyncByteStream):
    def __init__(self, stream: typing.AsyncIterable[bytes], request: httpx.Request) -> None:
        self._stream = stream
        self._request = request

    async def __aiter__(self) -> typing.AsyncIterator[bytes]:
        with _map_httpcore_exceptions(self._request):
            async for chunk in self._stream:
                yield chunk

    async def aclose(self) -> None:
        aclose = getattr(self._stream, "aclose", None)
        if aclose is not None:
            await aclose()
