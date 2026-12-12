"""The signup lookup: a fixed chain of free sources, no model call. Runs on
the verified account email read from the user row, never from a request."""

from __future__ import annotations

import asyncio
import logging
from typing import Any
from uuid import UUID

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.llm.base import BaseLLMProvider
from app.core.llm.provider import get_llm_provider
from app.core.settings import settings
from app.db import onboarding_drafts as drafts_db
from app.db import pipeline_step as pipeline_step_db
from app.db import users as users_db
from app.schemas.onboarding import ROW_KEYS, FoundRow, LookupStatus
from app.services.onboarding.sources import (
    domain_site,
    github,
    gravatar,
    personal_site,
    site_profile,
)
from app.services.sourcing_client import SourcingClient, SourcingError
from app.utils.http_client import get_client, get_public_web_client

logger = logging.getLogger(__name__)

_MAX_VALUE = 300
_THIN_BELOW = 3
_SPECIAL_KEYS = ("name", "about")


def normalise(rows: list[FoundRow]) -> list[FoundRow]:
    """One row per key, trimmed. A row with no value or no source URL is
    dropped, and so is any key the screen has no place for."""
    kept: dict[str, FoundRow] = {}
    for row in rows:
        value = row.value.strip()[:_MAX_VALUE]
        if not value or not row.source_url.strip():
            continue
        if row.key not in ROW_KEYS and row.key not in _SPECIAL_KEYS:
            continue
        kept.setdefault(row.key, row.model_copy(update={"value": value}))
    return list(kept.values())


def status_for(rows: list[FoundRow]) -> LookupStatus:
    if not rows:
        return "nothing"
    return "found" if len(rows) >= _THIN_BELOW else "thin"


async def _timed_step(db: AsyncSession, run_id: UUID, name: str, work, budget: float):
    step = await pipeline_step_db.start_step(db, pipeline_run_id=run_id, step_name=name)
    try:
        async with asyncio.timeout(budget):
            rows = await work()
    except TimeoutError:
        await pipeline_step_db.finish_step(db, step_id=step.id, status="failed", error="timed_out")
        return []
    except Exception as exc:  # noqa: BLE001 - a source failing must not fail the lookup
        await pipeline_step_db.finish_step(
            db, step_id=step.id, status="failed", error=type(exc).__name__
        )
        return []
    await pipeline_step_db.finish_step(
        db, step_id=step.id, status="succeeded", output={"rows": len(rows)}
    )
    return rows


async def run_lookup(
    db: AsyncSession, *, user_id: UUID, run_id: UUID, client: SourcingClient | None
) -> None:
    user = await users_db.get_user_by_id(db, user_id=user_id)
    draft = await drafts_db.get_draft(db, user_id=user_id)
    if user is None or draft is None:
        return

    # The name row came from Google at sign-in; everything else is read again.
    rows = [FoundRow.model_validate(item) for item in draft.found if item.get("key") == "name"]

    domain = domain_site.work_domain(user.email)
    if domain is not None and client is not None:
        rows += await _timed_step(
            db,
            run_id,
            "company_site",
            lambda: domain_site.read(client, domain),
            settings.onboarding_lookup_timeout_seconds,
        )

    if settings.onboarding_person_lookup_enabled:
        http = build_http()
        for step, source in (("github", github.read), ("gravatar", gravatar.read)):
            rows += await _timed_step(
                db,
                run_id,
                step,
                lambda source=source: source(http, user.email),
                settings.onboarding_lookup_timeout_seconds,
            )

        site = next((row.value for row in rows if row.key == "website"), None)
        if site and site.startswith(("http://", "https://")):
            page = await _timed_step(
                db,
                run_id,
                "personal_site",
                lambda: _read_site(site),
                settings.onboarding_lookup_timeout_seconds,
            )
            rows += page

    found = normalise(rows)
    await drafts_db.set_found(
        db,
        user_id=user_id,
        found=rows_as_json(found),
        status=status_for(found),
    )
    logger.info(
        "onboarding lookup finished: %d rows from %s",
        len(found),
        sorted({row.source_name for row in found}),
    )


async def _read_site(site: str) -> list[FoundRow]:
    """The site's description, then role and employer as the site states them."""
    page = await personal_site.fetch(build_public_web(), site)
    if page is None:
        return []
    rows = [row for row in [personal_site.about_row(*page)] if row]
    try:
        rows += await site_profile.read(build_provider(), page)
    except Exception as exc:  # noqa: BLE001 - a model failure must not lose the description
        logger.info("onboarding lookup: site read failed (%s)", type(exc).__name__)
    return rows


def build_provider() -> BaseLLMProvider:
    return get_llm_provider()


def build_http() -> httpx.AsyncClient:
    return get_client()


def build_public_web() -> httpx.AsyncClient:
    return get_public_web_client()


def build_client() -> SourcingClient | None:
    try:
        return SourcingClient.from_settings()
    except SourcingError:
        return None


def rows_as_json(rows: list[FoundRow]) -> list[dict[str, Any]]:
    return [row.model_dump(mode="json") for row in rows]
