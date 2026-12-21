"""What inroad-agents' Resume Tailor works from: one role as the company's
research lists it, what the company does, and the resume's own words. The
person's contact details never leave here."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.db import companies as companies_db
from app.db import profiles as profiles_db
from app.db import research_run as research_run_db
from app.schemas.dossier import CompanyDossier, RolePosting
from app.schemas.resume import ResumeParseResult

_NO_COMPANY = AppError("company_not_found", "Company not found", status_code=404)
_NO_RESUME = AppError(
    "no_resume", "Upload your resume first; tailoring works from its own words.", status_code=409
)
_MAX_BULLET_CHARS = 1200


def _role(
    postings: list[RolePosting], wanted: str | None, matched: str | None
) -> RolePosting | None:
    for name in (wanted, matched):
        if name:
            found = next((p for p in postings if p.title.lower() == name.strip().lower()), None)
            if found:
                return found
    return postings[0] if postings else None


async def tailor_input(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, company_id: UUID, role: str | None
) -> dict[str, Any]:
    company = await companies_db.get_company(
        db, user_id=user_id, company_id=company_id, goal_id=goal_id
    )
    if company is None:
        raise _NO_COMPANY
    profile = await profiles_db.get_profile_by_user_id(db, user_id=user_id)
    if profile is None or not profile.resume_parsed_json:
        raise _NO_RESUME
    resume = ResumeParseResult.model_validate(profile.resume_parsed_json)
    raw = await research_run_db.latest_raw_by_company(
        db, user_id=user_id, goal_id=goal_id, company_ids=[company_id]
    )
    dossier = CompanyDossier.model_validate(raw[company_id]) if company_id in raw else None
    postings = dossier.hiring.role_postings if dossier and dossier.hiring else []
    chosen = _role(postings, role, company.matched_role_title)
    title = chosen.title if chosen else (role or company.matched_role_title or "")
    return {
        "company": {
            "name": company.homepage_title or company.domain,
            "domain": company.domain,
            "what_it_does": dossier.profile.what_it_does if dossier and dossier.profile else None,
        },
        "role": {
            "title": title,
            "skills": chosen.skills if chosen else [],
            "department": chosen.department if chosen else None,
            "location": chosen.location if chosen else None,
            "url": chosen.url if chosen else company.matched_role_url,
        },
        "roles": [p.title for p in postings],
        "resume": {
            "summary": resume.summary,
            "skills": resume.skills,
            "work_history": [
                {
                    "company": w.company,
                    "title": w.title,
                    "start_date": w.start_date,
                    "end_date": w.end_date,
                    "description": (w.description or "")[:_MAX_BULLET_CHARS],
                }
                for w in resume.work_history
            ],
            "projects": [
                {"name": p.name, "description": (p.description or "")[:_MAX_BULLET_CHARS]}
                for p in resume.projects
            ],
        },
    }
