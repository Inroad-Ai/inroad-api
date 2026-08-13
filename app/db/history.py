"""In-memory log of recent research runs, one bucket per user. Resets on
restart, capped per user."""

from __future__ import annotations

from typing import Optional
from uuid import UUID

from app.core.config import settings
from app.schemas.dossier import CompanyDossier


class RunHistory:
    def __init__(self, limit: Optional[int] = None) -> None:
        self._limit = limit
        self._runs: dict[Optional[UUID], list[CompanyDossier]] = {}

    @property
    def limit(self) -> int:
        return self._limit if self._limit is not None else settings.history_limit

    def add(self, user_id: Optional[UUID], dossier: CompanyDossier) -> None:
        """user_id is None for runs from routes with no authenticated caller.
        Those land in their own bucket that no reader can name."""
        runs = self._runs.setdefault(user_id, [])
        runs.insert(0, dossier)
        del runs[self.limit :]

    def recent(self, user_id: Optional[UUID]) -> list[CompanyDossier]:
        return list(self._runs.get(user_id, ()))

    def clear(self) -> None:
        self._runs.clear()

    def __len__(self) -> int:
        return sum(len(runs) for runs in self._runs.values())


history = RunHistory()
