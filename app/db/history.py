"""In-memory log of recent research runs.

Same deal as cache.py: in-process on purpose, resets on restart, capped so a
long-lived server can't grow without bound.
"""

from __future__ import annotations

from typing import Optional

from app.core.config import settings
from app.schemas.dossier import CompanyDossier


class RunHistory:
    """Most recent first, truncated to HISTORY_LIMIT entries.

    Only real fetches are recorded. A cache hit is not a new run, so it does
    not produce a second history entry for the same work.
    """

    def __init__(self, limit: Optional[int] = None) -> None:
        # None means "read the live setting", matching TTLCache.
        self._limit = limit
        self._runs: list[CompanyDossier] = []

    @property
    def limit(self) -> int:
        return self._limit if self._limit is not None else settings.history_limit

    def add(self, dossier: CompanyDossier) -> None:
        self._runs.insert(0, dossier)
        # Trim on every write rather than on read, so the list never exceeds
        # the cap even momentarily.
        del self._runs[self.limit :]

    def recent(self) -> list[CompanyDossier]:
        """Newest first. Returns a copy so callers can't mutate the log."""
        return list(self._runs)

    def clear(self) -> None:
        self._runs.clear()

    def __len__(self) -> int:
        return len(self._runs)


# Process-wide instance, reset between tests by tests/conftest.py.
history = RunHistory()
