"""A running search as server-sent events: the whole run each time something in
it changed, until it ends. The web app reads the run itself when this fails."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable

import anyio

from app.pipelines.meet_people.schemas.meet import MeetPeopleRun

logger = logging.getLogger(__name__)

POLL_SECONDS = 1.0
KEEP_ALIVE_SECONDS = 10.0
# Longer than a search takes. The web app opens a new stream if one still runs.
MAX_SECONDS = 600.0
RUNNING = ("pending", "running")


async def follow(
    first: MeetPeopleRun,
    read: Callable[[], Awaitable[MeetPeopleRun]],
    *,
    poll: float = POLL_SECONDS,
    keep_alive: float = KEEP_ALIVE_SECONDS,
    limit: float = MAX_SECONDS,
) -> AsyncIterator[str]:
    run, sent = first, ""
    started = last = time.monotonic()
    while True:
        body = run.model_dump_json()
        now = time.monotonic()
        if body != sent:
            sent, last = body, now
            yield f"data: {body}\n\n"
        elif now - last >= keep_alive:
            last = now
            yield ": keep-alive\n\n"
        if run.status not in RUNNING or now - started >= limit:
            return
        await asyncio.sleep(poll)
        try:
            # Leaving the page cancels the stream. Cancelling a read midway would
            # also cancel the clean up of its database connection.
            with anyio.CancelScope(shield=True):
                run = await read()
        except Exception as exc:  # noqa: BLE001 - the response has started; the web app reads the run itself
            logger.warning("meet people stream ended early: %s", type(exc).__name__)
            return
