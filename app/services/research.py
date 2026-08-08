"""The orchestrator. This module is the whole point of the project.

Three independent lookups, run concurrently, each with its own deadline, none
of which can take down the other two. Total wall time is the slowest single
call, not the sum.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Awaitable, Callable, Optional

import httpx

from app.core.config import settings
from app.db.cache import cache
from app.db.history import history
from app.schemas.dossier import CompanyDossier
from app.services.hiring import check_hiring
from app.services.homepage import fetch_homepage
from app.services.news import fetch_news

logger = logging.getLogger(__name__)


def _describe(exc: BaseException) -> str:
    """Turn an exception into something a UI can show without leaking a traceback."""
    if isinstance(exc, (TimeoutError, asyncio.TimeoutError)):
        return f"timed out after {settings.service_timeout:g}s"
    if isinstance(exc, httpx.HTTPStatusError):
        return f"upstream returned {exc.response.status_code}"
    if isinstance(exc, httpx.ConnectTimeout):
        return "connection timed out"
    if isinstance(exc, httpx.ConnectError):
        return "could not connect"
    if isinstance(exc, httpx.HTTPError):
        return f"request failed: {type(exc).__name__}"
    return f"{type(exc).__name__}: {exc}"


async def _run_tool(
    name: str,
    call: Callable[[], Awaitable[Any]],
    results: dict[str, Any],
    errors: dict[str, str],
) -> None:
    """Run one tool under its own deadline and never raise.

    Swallowing here is not laziness, it is the contract. asyncio.TaskGroup
    cancels every sibling the moment one child raises, so a tool that let its
    exception escape would take the other two down with it. Instead each
    failure is recorded and the dossier comes back partial.
    """
    started = time.perf_counter()
    try:
        async with asyncio.timeout(settings.service_timeout):
            results[name] = await call()
    except (TimeoutError, asyncio.TimeoutError):
        errors[name] = f"timed out after {settings.service_timeout:g}s"
        logger.warning("tool %s timed out", name)
    except asyncio.CancelledError:
        # The whole request is being torn down: let this one propagate.
        raise
    except Exception as exc:  # noqa: BLE001 - deliberate catch-all, see docstring
        errors[name] = _describe(exc)
        logger.warning("tool %s failed: %s", name, exc)
    finally:
        logger.info("tool %s took %.0fms", name, (time.perf_counter() - started) * 1000)


async def run_research(
    domain: str,
    client: Optional[httpx.AsyncClient] = None,
    *,
    use_cache: bool = True,
) -> CompanyDossier:
    """Fan out to all three tools and assemble a dossier from whatever came back.

    A cache hit short-circuits the whole fan-out: no TaskGroup, no outbound
    HTTP, `from_cache=True` and an elapsed_ms of roughly zero.
    """
    started = time.perf_counter()

    if use_cache:
        cached = cache.get(domain)
        if cached is not None:
            logger.info("cache hit for %s", domain)
            # model_copy rather than mutation: the cached object is shared with
            # every future hit and with the history log, so flipping from_cache
            # on it in place would corrupt both.
            return cached.model_copy(
                update={
                    "from_cache": True,
                    "elapsed_ms": int((time.perf_counter() - started) * 1000),
                }
            )

    results: dict[str, Any] = {}
    errors: dict[str, str] = {}

    tools: dict[str, Callable[[], Awaitable[Any]]] = {
        "homepage": lambda: fetch_homepage(domain, client),
        "news": lambda: fetch_news(domain, client),
        "hiring": lambda: check_hiring(domain, client),
    }

    try:
        # Backstop only. In normal operation every child finishes or times out
        # on its own budget well inside this.
        async with asyncio.timeout(settings.total_timeout):
            async with asyncio.TaskGroup() as tg:
                for name, call in tools.items():
                    tg.create_task(_run_tool(name, call, results, errors), name=name)
    except (TimeoutError, asyncio.TimeoutError):
        for name in tools:
            if name not in results:
                errors.setdefault(name, "cancelled by overall request timeout")
        logger.error("overall research timeout for %s", domain)

    dossier = CompanyDossier(
        domain=domain,
        homepage=results.get("homepage"),
        news=results.get("news"),
        hiring=results.get("hiring"),
        errors=errors,
        partial=bool(errors),
        from_cache=False,
        elapsed_ms=int((time.perf_counter() - started) * 1000),
    )

    # Store even partial dossiers. The alternative - retrying a dead site on
    # every request for an hour - is worse than serving a stale "homepage
    # unavailable", and the errors map says exactly what was missing.
    if use_cache:
        cache.set(domain, dossier)

    # Only real fetches land in history; cache hits returned above never reach
    # this line.
    history.add(dossier)

    return dossier


def get_recent_history() -> list[CompanyDossier]:
    """Recent runs, newest first, capped at HISTORY_LIMIT.

    In-memory only: this empties on restart and is per-process, so it is not
    shared across workers.
    """
    return history.recent()
