"""arq cron job: copy the industries inroad-sourcing published
(services/copy.py). Runs some hours after sourcing's 03:15 UTC refresh, and
again later in the day in case a held version was approved. A fixed job id
keeps two runs from overlapping; off unless INROAD_EXPLORE_COPY_ENABLED,
and it does nothing without a configured sourcing client."""

from __future__ import annotations

import logging
from typing import Any

from arq import cron

from app.core.settings import settings
from app.db.session import async_session_factory
from app.pipelines.industry_explore.services import copy
from app.pipelines.industry_explore.services.industry_client import IndustryClient
from app.services.sourcing_client import SourcingError, SourcingNotConfigured

logger = logging.getLogger(__name__)

JOB_ID = "api-copy-industries"
HOURS = {6, 12, 18}
JOB_TIMEOUT_SECONDS = 10 * 60
_sessions: copy.Sessions = async_session_factory


async def copy_industries(ctx: dict[str, Any]) -> dict[str, Any]:
    if not settings.explore_copy_enabled:
        return {"enabled": False}
    try:
        client = IndustryClient.from_settings()
    except SourcingNotConfigured:
        return {"enabled": True, "configured": False}
    try:
        report = await copy.copy_new_versions(_sessions, client)
    except SourcingError as exc:
        logger.warning("explore copy failed", extra={"extra_fields": {"reason": str(exc)}})
        report = {"error": str(exc)}
    finally:
        await client.aclose()
    return {"enabled": True, "configured": True, **report}


def cron_job() -> Any:
    return cron(
        copy_industries,
        hour=HOURS,
        minute={20},
        job_id=JOB_ID,
        unique=True,
        run_at_startup=False,
        timeout=JOB_TIMEOUT_SECONDS,
    )
