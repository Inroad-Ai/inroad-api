"""The signup lookup: a fixed chain of free sources, no model call. Runs on
the verified account email read from the user row, never from a request."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.llm.base import BaseLLMProvider, LLMError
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
    portfolio,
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


async def timed_step(db: AsyncSession, run_id: UUID, name: str, work, budget: float):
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
        db,
        step_id=step.id,
        status="succeeded",
        output={
            "rows": len(rows),
            "keys": [row.key for row in rows if isinstance(row, FoundRow)],
        },
    )
    return rows


async def _save_so_far(db: AsyncSession, *, user_id: UUID, rows: list[FoundRow]) -> None:
    """Step 1 polls the draft, so each source's facts show as soon as it finishes."""
    await drafts_db.set_found(
        db, user_id=user_id, found=rows_as_json(normalise(rows)), status="pending"
    )


async def run_lookup(
    db: AsyncSession, *, user_id: UUID, run_id: UUID, client: SourcingClient | None
) -> None:
    user = await users_db.get_user_by_id(db, user_id=user_id)
    draft = await drafts_db.get_draft(db, user_id=user_id)
    if user is None or draft is None:
        return

    # The name row came from Google at sign-in; everything else is read again.
    rows = [FoundRow.model_validate(item) for item in draft.found if item.get("key") == "name"]

    async def save_so_far(so_far: list[FoundRow]) -> None:
        await _save_so_far(db, user_id=user_id, rows=so_far)

    found = await collect(
        db, email=user.email, run_id=run_id, client=client, rows=rows, on_source=save_so_far
    )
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


async def collect(
    db: AsyncSession,
    *,
    email: str,
    run_id: UUID,
    client: SourcingClient | None,
    rows: list[FoundRow],
    on_source: Callable[[list[FoundRow]], Awaitable[None]] | None = None,
) -> list[FoundRow]:
    """Every public source for one proven address, each timed as a step of the run.
    Signup and the profile page both read through here, so they cannot drift apart.
    `on_source` gets everything read so far each time a source finishes."""
    rows = list(rows)
    domain = domain_site.work_domain(email)
    if domain is not None and client is not None:
        rows += await timed_step(
            db,
            run_id,
            "company_site",
            lambda: domain_site.read(client, domain),
            settings.onboarding_lookup_timeout_seconds,
        )
        if on_source is not None:
            await on_source(rows)

    if settings.onboarding_person_lookup_enabled:
        http = build_http()
        for step, source in (("github", github.read), ("gravatar", gravatar.read)):
            rows += await timed_step(
                db,
                run_id,
                step,
                lambda source=source: source(http, email),
                settings.onboarding_lookup_timeout_seconds,
            )
            if on_source is not None:
                await on_source(rows)

        site = next((row.value for row in rows if row.key == "website"), None)
        if site and site.startswith(("http://", "https://")):
            page = await timed_step(
                db,
                run_id,
                "personal_site",
                lambda: _read_site(site),
                settings.onboarding_lookup_timeout_seconds,
            )
            rows += page
            if on_source is not None:
                await on_source(rows)

    return normalise(rows)


async def _read_site(site: str) -> list[FoundRow]:
    """The site's description, the profiles it links to, then role and employer as
    its pages state them. A resume the site links to is not downloaded or parsed here:
    this runs for every signup in the background, and a file read and model call per
    person costs too much time and money. A pasted link reads it instead."""
    try:
        provider: BaseLLMProvider | None = build_provider()
    except LLMError as exc:
        logger.info("onboarding lookup: no model for the site (%s)", type(exc).__name__)
        provider = None
    budget = settings.onboarding_lookup_timeout_seconds
    # The GitHub profile that named this site was already read, so it is not read again.
    read = await portfolio.read(
        site,
        web_http=build_public_web(),
        site_provider=provider,
        pages_seconds=budget * 0.35,
        parts_seconds=budget * 0.55,
    )
    if read.url is None:
        return []
    rows = list(read.rows)
    if read.about:
        rows.insert(
            0,
            FoundRow(
                key="about",
                value=read.about,
                source="public",
                source_name=personal_site.SOURCE_NAME,
                source_url=read.url,
                read_at=datetime.now(UTC),
            ),
        )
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
