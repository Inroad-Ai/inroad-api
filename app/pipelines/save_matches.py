"""Node: saves each matched company as soon as discovery has proven it and
Stage B found it fits, before any research, so the person sees it at once.
Research is started by the person, on the companies they pick."""

from __future__ import annotations

from typing import Any

from app.pipelines.state import CompanyMatchState
from app.pipelines.step_logging import logged_step
from app.services import companies as companies_service
from app.services import run_stop


@logged_step("save_matches")
async def save_matches(state: CompanyMatchState) -> dict[str, Any]:
    await run_stop.ensure_not_stopped(state.db, state.pipeline_run_id)
    company_ids = []
    for candidate in state.candidates:
        company = await companies_service.save_candidate(
            state.db, user_id=state.user_id, goal_id=state.goal_id, candidate=candidate
        )
        company_ids.append(company.id)
    return {"saved_company_ids": company_ids}
