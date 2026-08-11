"""In-memory log of recent research runs. Resets on restart, capped."""

from __future__ import annotations

from typing import Optional

from app.core.config import settings
from app.schemas.dossier import CompanyDossier


class RunHistory:
    def __init__(self, limit: Optional[int] = None) -> None:
        self._limit = limit
        self._runs: list[CompanyDossier] = []

    @property
    def limit(self) -> int:
        return self._limit if self._limit is not None else settings.history_limit

    def add(self, dossier: CompanyDossier) -> None:
        self._runs.insert(0, dossier)
        del self._runs[self.limit :]

    def recent(self) -> list[CompanyDossier]:
        return list(self._runs)

    def clear(self) -> None:
        self._runs.clear()

    def __len__(self) -> int:
        return len(self._runs)


history = RunHistory()
