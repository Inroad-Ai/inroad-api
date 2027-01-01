"""Matches saved while the search still runs, so each job shows as soon as it
is proven and fits. They are judged exactly as the final list is, which still
decides the order, and a job already shown is never taken back by it."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable

from app.db.session import async_session_factory
from app.pipelines.state import CompanyMatchState
from app.schemas.sourcing import SourcingDiscoveredCompany, SourcingDiscoveryRun
from app.services import companies as companies_service
from app.services import match_discovery, match_widen, run_stop
from app.services import matching as matching_service
from app.services.preference_fit import Learned

logger = logging.getLogger(__name__)


class LiveMatches:
    """One search's early matches: at most `wanted`, each company judged once."""

    def __init__(self, state: CompanyMatchState, *, wanted: int) -> None:
        self._state = state
        self._room = wanted
        self._judged: set[str] = set()

    def reader(
        self, *, skip: set[str], learned: Learned
    ) -> Callable[[SourcingDiscoveryRun], Awaitable[None]]:
        async def on_read(run: SourcingDiscoveryRun) -> None:
            await run_stop.ensure_not_stopped(self._state.db, self._state.pipeline_run_id)
            # A lead with no open role is not a job to show early.
            new = [
                c
                for c in run.partial_candidates
                if c.posting and c.domain not in skip and c.domain not in self._judged
            ]
            if not new or self._room <= 0:
                return
            self._judged |= {c.domain for c in new}
            try:
                await self._save(new, learned)
            except Exception:  # noqa: BLE001 - shown early only; the final save follows
                logger.warning("early matches not saved", exc_info=True)

        return on_read

    async def _save(self, new: list[SourcingDiscoveredCompany], learned: Learned) -> None:
        state = self._state
        ranked = match_discovery.rank(
            new,
            state.profile,
            wanted=self._room,
            learned=learned,
            max_age=match_widen.max_age(state.widen),
        )
        # Its own session: a failed write must not break the search's.
        async with async_session_factory() as db:
            for candidate in ranked.candidates:
                company = await companies_service.save_candidate(
                    db, user_id=state.user_id, goal_id=state.goal_id, candidate=candidate
                )
                await matching_service.record_saved(
                    db, run_id=state.pipeline_run_id, company_ids=[company.id]
                )
                self._room -= 1
