"""What onboarding found about a person, as short labelled facts for the
Journey Recommender: role, company and location from the lookup or their own
edits, and their latest title and skills from the resume. Never links or
contact details."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.db import profiles as profiles_db
from app.schemas.resume import ResumeParseResult
from app.services.onboarding import drafts

_ROWS = {"role": "Role", "company": "Company", "location": "Location"}
_MAX_SKILLS = 8


async def facts_for(db: AsyncSession, *, user_id: UUID) -> dict[str, str]:
    facts: dict[str, str] = {}
    draft = await drafts.get_draft(db, user_id=user_id)
    for row in draft.rows if draft else []:
        if row.key in _ROWS and row.value:
            facts[_ROWS[row.key]] = row.value[:200]
    profile = await profiles_db.get_profile_by_user_id(db, user_id=user_id)
    if profile is not None and profile.resume_parsed_json:
        resume = ResumeParseResult.model_validate(profile.resume_parsed_json)
        latest = next((w.title for w in resume.work_history if w.title), None)
        if latest:
            facts["Latest title"] = latest[:200]
        if resume.skills:
            facts["Skills"] = ", ".join(resume.skills[:_MAX_SKILLS])[:200]
    return facts
