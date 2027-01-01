"""Lets an OAuth link be finished once, counted in the shared Redis."""

from __future__ import annotations

import logging

from app.core import rate_limit

logger = logging.getLogger(__name__)

# As long as the signed state itself lives.
_TTL_SECONDS = 600


async def claim(link_id: str) -> bool:
    """False when this link has already been used."""
    try:
        uses, _ = await rate_limit.store.increment(f"inroad:oauth-used:{link_id}", _TTL_SECONDS)
    except rate_limit.RateLimitStoreUnavailable:
        # Fails open, like the limits: the user or browser check still applies,
        # and the provider refuses a code it has already exchanged.
        logger.warning("could not record a used oauth link")
        return True
    return uses == 1
