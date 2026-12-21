import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from app.pipelines.state import MatchCandidate


class ResearchPool:
    """Shared by one scan's research branches: how many run at once, and the
    spare matches a branch takes when its own company cannot be researched."""

    def __init__(self, *, limit: int, spares: list[MatchCandidate]) -> None:
        self._slots = asyncio.Semaphore(limit)
        self._spares = list(spares)

    @asynccontextmanager
    async def slot(self) -> AsyncIterator[None]:
        async with self._slots:
            yield

    def take_spare(self) -> MatchCandidate | None:
        return self._spares.pop(0) if self._spares else None
