"""Copies the industries inroad-sourcing published (LLD step 8): asks for the
newest version of each, reads only the ones newer than ours, and replaces
each industry in its own transaction, so one bad industry never stops the
others and a page never mixes two versions."""

from __future__ import annotations

import logging
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.pipelines.industry_explore.db import industries as industries_db
from app.pipelines.industry_explore.services.industry_client import IndustryClient
from app.services.sourcing_client import SourcingError

logger = logging.getLogger(__name__)

Sessions = Callable[[], AbstractAsyncContextManager[AsyncSession]]


async def copy_new_versions(sessions: Sessions, client: IndustryClient) -> dict[str, Any]:
    published = await client.list_versions()
    async with sessions() as db:
        ours = await industries_db.versions(db)
    copied: list[str] = []
    failed: list[str] = []
    for version in published.industries:
        if ours.get(version.slug, 0) >= version.version:
            continue
        try:
            detail = await client.get_industry(version.slug)
            async with sessions() as db:
                written = await industries_db.replace(db, detail)
                await db.commit()
        except SourcingError as exc:
            # Recoverable: the next run asks again; our last copy stays.
            logger.warning(
                "explore copy failed",
                extra={"extra_fields": {"industry": version.slug, "reason": str(exc)}},
            )
            failed.append(version.slug)
            continue
        if written:
            copied.append(f"{version.slug}@{detail.version}")
    return {"published": len(published.industries), "copied": copied, "failed": failed}
