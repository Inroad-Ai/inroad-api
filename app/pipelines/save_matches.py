"""Node: saves each matched company as soon as discovery has proven it and
Stage B found it fits, before any research, so the person sees it at once.
Research is started by the person, on the companies they pick."""

from __future__ import annotations

from typing import Any

from app.pipelines.state import CompanyMatchState
from app.pipelines.step_logging import logged_step
from app.services import companies as companies_service


@logged_step("save_matches")
async def save_matches(state: CompanyMatchState) -> dict[str, Any]:
    company_ids = []
    for candidate in state.candidates:
        company = await companies_service.save_matched_company(
            state.db,
            user_id=state.user_id,
            goal_id=state.goal_id,
            domain=candidate.domain,
            matched_role_title=candidate.matched_role_title,
            matched_role_url=candidate.matched_role_url,
            matched_posted_text=candidate.matched_posted_text,
            fit_score=candidate.fit_score,
            fit_reasons=candidate.fit_reasons or None,
            verified_via=candidate.verified_via,
            match_source=candidate.match_source,
        )
        company_ids.append(company.id)
    return {"saved_company_ids": company_ids}
