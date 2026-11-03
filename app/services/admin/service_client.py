"""Small, fail-closed client for the admin deployment's private peers."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

import httpx

from app.core.service_tokens import ServiceTokenSigner, ServiceTokensNotConfigured


class AdminPeerError(Exception):
    def __init__(self, status_code: int, code: str = "admin_peer_unavailable") -> None:
        self.status_code = status_code
        self.code = code
        super().__init__(code)


class AdminPeerClient:
    def __init__(
        self,
        *,
        base_url: str,
        audience: str,
        transport: httpx.AsyncBaseTransport | None = None,
        signer: Callable[..., Awaitable[str]] | None = None,
    ) -> None:
        if not base_url:
            raise AdminPeerError(503, "admin_peer_not_configured")
        if signer is None:
            try:
                signer = ServiceTokenSigner.from_admin_settings()
            except ServiceTokensNotConfigured as exc:
                raise AdminPeerError(503, "admin_service_auth_unavailable") from exc
        self._signer = signer
        self._base_url = base_url.rstrip("/")
        self._audience = audience
        self._transport = transport

    async def request(
        self,
        method: str,
        path: str,
        *,
        scope: str,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        actor_id: str | None = None,
        reason: str | None = None,
    ) -> Any:
        token = await self._signer(audience=self._audience, scope=scope)
        headers = {"Authorization": f"Bearer {token}"}
        if actor_id is not None and reason is not None:
            headers["Inroad-Admin-Actor"] = actor_id
            headers["Inroad-Admin-Reason"] = reason
        try:
            async with httpx.AsyncClient(
                timeout=10,
                follow_redirects=False,
                trust_env=False,
                transport=self._transport,
            ) as client:
                response = await client.request(
                    method,
                    self._base_url + path,
                    params=params,
                    json=json_body,
                    headers=headers,
                )
        except httpx.HTTPError as exc:
            raise AdminPeerError(503) from exc
        if response.status_code >= 400:
            raise AdminPeerError(response.status_code)
        if response.status_code == 204:
            return None
        return response.json()
