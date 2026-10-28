"""arq cron job: the opportunity sync with inroad-intelligence
(services/opportunity_sync.py). A fixed job id keeps two runs from
overlapping; unconfigured, it does nothing."""

from __future__ import annotations

import logging
from typing import Any

from arq import cron

from app.db.session import async_session_factory
from app.services import opportunity_sync
from app.services.intelligence_client import (
    IntelligenceClient,
    IntelligenceError,
    IntelligenceNotConfigured,
)

logger = logging.getLogger(__name__)

JOB_ID = "api-sync-opportunities"
MINUTES = set(range(0, 60, 10))
JOB_TIMEOUT_SECONDS = 8 * 60  # under the 10-minute interval
_sessions: opportunity_sync.Sessions = async_session_factory


async def sync_opportunities(ctx: dict[str, Any]) -> dict[str, Any]:
    try:
        client = IntelligenceClient.from_settings()
    except IntelligenceNotConfigured:
        return {"configured": False}
    try:
        report: dict[str, Any] = await opportunity_sync.sync(_sessions, client)
    except IntelligenceError as exc:
        # Recoverable: the next run starts from the stored cursor and ledger.
        logger.warning("opportunity sync failed", extra={"extra_fields": {"reason": str(exc)}})
        report = {"error": str(exc)}
    finally:
        await client.aclose()
    return {"configured": True, **report}


def cron_job() -> Any:
    return cron(
        sync_opportunities,
        minute=MINUTES,
        job_id=JOB_ID,
        unique=True,
        run_at_startup=False,
        timeout=JOB_TIMEOUT_SECONDS,
    )
