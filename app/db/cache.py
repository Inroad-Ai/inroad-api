"""In-process TTL cache. Resets on restart, not shared between workers."""

from __future__ import annotations

import time
from typing import Any

from app.core.config import settings


class TTLCache:
    def __init__(self, ttl_seconds: float | None = None) -> None:
        # None means "read the live setting on each access", so a
        # monkeypatched settings.cache_ttl_seconds takes effect immediately.
        self._ttl = ttl_seconds
        self._entries: dict[str, tuple[float, Any]] = {}

    @property
    def ttl(self) -> float:
        return self._ttl if self._ttl is not None else settings.cache_ttl_seconds

    def set(self, key: str, value: Any) -> None:
        # monotonic, not time.time(): immune to the wall clock jumping.
        self._entries[key] = (time.monotonic(), value)

    def get(self, key: str) -> Any | None:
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
        return self.get(key) is not None


# Shared across users: public company data only, keyed by domain.
cache = TTLCache()
# Per-user Apollo/Hunter overlays, keyed by user, domain and provider names.
# Never merged back into `cache`.
restricted_cache = TTLCache()
