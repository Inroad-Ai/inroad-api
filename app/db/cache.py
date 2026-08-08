"""A small in-process TTL cache.

Deliberately not Redis and deliberately its own file. Keeping it separate from
the orchestrator means run_research() reads as "check cache, else fan out,
else store" without any expiry bookkeeping inline, and it means this can be
swapped for a real cache (or a Postgres-backed one) later by replacing one
module.

State lives in the process, so it resets on restart and is not shared between
workers. That is a known limitation, documented in the README.
"""

from __future__ import annotations

import time
from typing import Any, Optional

from app.core.config import settings


class TTLCache:
    """Dict keyed by domain, entries expire after CACHE_TTL_SECONDS.

    No background eviction thread: entries are purged lazily on read, which is
    all this needs given the key space is "domains someone asked about".

    Thread safety is not addressed because it isn't needed here. Every caller
    is on the same asyncio event loop, and none of these methods await, so no
    other task can interleave partway through one.
    """

    def __init__(self, ttl_seconds: Optional[float] = None) -> None:
        # None means "read the live setting on each access", so tests that
        # monkeypatch settings.cache_ttl_seconds take effect immediately.
        self._ttl = ttl_seconds
        self._entries: dict[str, tuple[float, Any]] = {}

    @property
    def ttl(self) -> float:
        return self._ttl if self._ttl is not None else settings.cache_ttl_seconds

    def set(self, key: str, value: Any) -> None:
        # monotonic, not time.time(): immune to the wall clock jumping.
        self._entries[key] = (time.monotonic(), value)

    def get(self, key: str) -> Optional[Any]:
        """Return the cached value, or None if missing or stale.

        A stale entry is removed on the way out, so the dict doesn't
        accumulate expired keys for domains nobody asks about again.
        """
        entry = self._entries.get(key)
        if entry is None:
            return None

        stored_at, value = entry
        if time.monotonic() - stored_at >= self.ttl:
            del self._entries[key]
            return None

        return value

    def clear(self) -> None:
        self._entries.clear()

    def __len__(self) -> int:
        return len(self._entries)

    def __contains__(self, key: str) -> bool:
        """Membership honours the TTL, so `key in cache` can't disagree with get()."""
        return self.get(key) is not None


# Process-wide instance. Imported by the orchestrator; tests reset it via the
# autouse fixture in tests/conftest.py.
cache = TTLCache()
