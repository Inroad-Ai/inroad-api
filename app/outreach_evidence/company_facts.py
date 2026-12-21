from __future__ import annotations

from app.models.company import Company
from app.outreach_evidence.schemas import Fact, FactKind, Strength
from app.schemas.dossier import CompanyProfile

_MAX_ROLES = 5


def _fact(id: str, text: str | None, strength: Strength, company: Company) -> Fact | None:
    if not text or not text.strip():
        return None
    return Fact(
        id=id,
        text=text.strip(),
        kind=FactKind.page,
        source_url=f"https://{company.domain}",
        strength=strength,
    )


def company_facts(company: Company) -> list[Fact]:
    """What research stored about the company, labelled by how specific it is:
    a recent reason to write beats a description of what the company does."""
    profile = CompanyProfile.model_validate(company.profile_json or {})
    roles = ", ".join(company.sample_roles[:_MAX_ROLES])
    candidates = [
        _fact("company-now", profile.why_reach_out_now, Strength.specific, company),
        _fact("company-challenge", profile.biggest_challenge, Strength.pointer, company),
        _fact(
            "company-roles", f"Hiring for: {roles}" if roles else None, Strength.pointer, company
        ),
        _fact("company-funding", profile.funding, Strength.pointer, company),
        _fact(
            "company-stack",
            f"Tech stack: {', '.join(profile.tech_stack)}" if profile.tech_stack else None,
            Strength.pointer,
            company,
        ),
        _fact(
            "company-does",
            profile.what_it_does or company.homepage_description,
            Strength.generic,
            company,
        ),
        _fact("company-problem", profile.problem_solved, Strength.generic, company),
    ]
    return [fact for fact in candidates if fact is not None]
