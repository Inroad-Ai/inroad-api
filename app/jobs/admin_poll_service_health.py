"""Periodic readiness sampler, deliberately independent of Slack success."""

from __future__ import annotations

import asyncio
from time import perf_counter
from typing import Any

import httpx

from app.core.arq_pool import get_arq_pool
from app.core.settings import settings
from app.db.admin import health_samples
from app.db.session import async_session_factory
from app.services.admin.slack_notify import notify


def _targets() -> dict[str, tuple[str, str]]:
    return {
        "inroad-api": (settings.admin_api_base_url, settings.arq_queue_name),
        "inroad-sourcing": (settings.sourcing_base_url, settings.sourcing_queue_name),
        "inroad-intelligence": (settings.intelligence_base_url, settings.intelligence_queue_name),
    }


async def _probe(name: str, base_url: str, queue_name: str) -> tuple[str, str, int | None, dict]:
    if not base_url:
        return name, "down", None, {"code": "not_configured", "queue_depth": None}
    started = perf_counter()
    try:
        async with httpx.AsyncClient(
            timeout=settings.admin_health_timeout_seconds, trust_env=False
        ) as client:
            response = await client.get(f"{base_url.rstrip('/')}/ready")
        latency_ms = round((perf_counter() - started) * 1000)
        status = (
            "ok"
            if response.status_code == 200
            else "degraded"
            if response.status_code == 503
            else "down"
        )
        details: dict[str, Any] = {"http_status": response.status_code}
        try:
            details["queue_depth"] = int(await get_arq_pool().zcard(queue_name))
        except Exception:  # queue telemetry must not discard a readiness sample
            details["queue_depth"] = None
        try:
            dependencies = response.json().get("dependencies", {})
        except ValueError:
            dependencies = {}
        if isinstance(dependencies, dict):
            details["dependencies"] = dependencies
        return name, status, latency_ms, details
    except httpx.HTTPError as exc:
        return (
            name,
            "down",
            round((perf_counter() - started) * 1000),
            {
                "error": type(exc).__name__,
                "queue_depth": None,
            },
        )


async def poll_service_health(_: dict) -> None:
    probes = await asyncio.gather(
        *(_probe(name, base_url, queue_name) for name, (base_url, queue_name) in _targets().items())
    )
    observations = probes
    async with async_session_factory() as db:
        previous = {row.service: row.status for row in await health_samples.latest(db)}
        for service, status, latency_ms, details in observations:
            await health_samples.add(
                db, service=service, status=status, latency_ms=latency_ms, details=details
            )
        await db.commit()
    for service, status, _latency_ms, _details in observations:
        before = previous.get(service)
        if before is not None and before != status:
            await notify(f"Inroad admin health: {service} changed from {before} to {status}.")
