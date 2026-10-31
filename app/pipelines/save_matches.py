"""Node: saves each matched company as soon as discovery has proven it and
Stage B found it fits, before any research, so the person sees it at once.
Research then fills each company in on its own (research_candidate)."""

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
            domain=candidate.domain,
            matched_role_title=candidate.matched_role_title,
            matched_role_url=candidate.matched_role_url,
            matched_posted_text=candidate.matched_posted_text,
        )
        company_ids.append(company.id)
    return {"saved_company_ids": company_ids}
