"""Asks sourcing's opportunity index for companies beside discovery. Never
fails a match run: a slow, disabled or broken index costs only its own
candidates and leaves a warning."""

from __future__ import annotations

import asyncio
import logging

from app.core.settings import settings
from app.pipelines.job_seeker.core.evidence import Converted, request_from, to_candidates
from app.schemas.sourcing import SourcingDiscoveryRequest
from app.services.match_notes import INDEX_UNREADABLE_WARNING
from app.services.sourcing_client import SourcingClient

logger = logging.getLogger(__name__)

EMPTY = Converted([], {})
WARNING = INDEX_UNREADABLE_WARNING


def enabled() -> bool:
    return settings.job_seeker_evidence_enabled


async def index_candidates(
    client: SourcingClient, discovery: SourcingDiscoveryRequest, *, limit: int
) -> tuple[Converted, list[str]]:
    if not enabled() or not discovery.roles:
        return EMPTY, []
    try:
        found = await asyncio.wait_for(
            client.search_opportunities(request_from(discovery, limit=limit)),
            timeout=settings.job_seeker_evidence_timeout_seconds,
        )
    # Broad on purpose: a bad payload or an unexpected bug in the index must
    # cost only these candidates, never the match run.
    except Exception as exc:
        logger.warning("job_seeker.index_unavailable %s", type(exc).__name__)
        return EMPTY, [WARNING]
    return to_candidates(found.items), []
