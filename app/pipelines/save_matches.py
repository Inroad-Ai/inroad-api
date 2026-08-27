"""Node: persists each researched candidate through the existing save path,
then stamps the matched_role_* columns that distinguish a company the
platform found from one manually researched by URL. Fan-in: runs once,
after every research_candidate branch has settled."""

from __future__ import annotations

from typing import Any

from app.pipelines.state import CompanyMatchState
from app.pipelines.step_logging import logged_step
from app.services import companies as companies_service


@logged_step("save_matches")
async def save_matches(state: CompanyMatchState) -> dict[str, Any]:
    company_ids = []
    for researched in state.researched:
        company = await companies_service.save_research_result(
            state.db, user_id=state.user_id, dossier=researched.dossier
        )
        await companies_service.set_matched_role(
            state.db,
            user_id=state.user_id,
            company_id=company.id,
            matched_role_title=researched.candidate.matched_role_title,
            matched_role_url=researched.candidate.matched_role_url,
            matched_posted_text=researched.candidate.matched_posted_text,
        )
        company_ids.append(company.id)
    return {"saved_company_ids": company_ids}
