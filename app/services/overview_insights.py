"""Everything the Overview shows about the person's companies, computed in
one pass over their latest research: the best companies to act on (each
with one next step), how many roles fit them, how fast each company is
hiring, and which skills the roles that fit them ask for."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.db import companies as companies_db
from app.db import people as people_db
from app.db import research_run as research_run_db
from app.models.company import Company
from app.models.person import Person
from app.schemas.company import (
    CompanySort,
    CompanyStage,
    HiringPoint,
    NextStep,
    NextStepContact,
    OverviewInsights,
    SkillDemand,
)
from app.schemas.dossier import CompanyDossier
from app.schemas.match_rating import RatingOut
from app.services import company_insights
from app.services import match_ratings as match_ratings_service
from app.services.company_insights import CompanyInsights
from app.services.profile import find_snapshot
from app.utils.skills import skill_key

# The most recently touched companies: enough for the charts to mean
# something without reading every saved company's research on each load.
_CONSIDERED = 30
_NEXT_STEPS = 5
_HIRING_SHOWN = 8
_SKILLS_SHOWN = 12
_DONE_STAGES = frozenset({CompanyStage.closed.value, CompanyStage.rejected.value})


async def overview(db: AsyncSession, *, user_id: UUID, goal_id: UUID) -> OverviewInsights:
    rows, _total = await companies_db.list_companies(
        db,
        user_id=user_id,
        search=None,
        stage=None,
        sort=CompanySort.updated_desc,
        page=1,
        page_size=_CONSIDERED,
        goal_id=goal_id,
    )
    taught = await match_ratings_service.taught(db, user_id=user_id, goal_id=goal_id)
    companies = [c for c in rows if c.stage not in _DONE_STAGES and not taught.passed_on(c.id)]
    ids = [c.id for c in companies]
    raw = await research_run_db.latest_raw_by_company(
        db, user_id=user_id, company_ids=ids, goal_id=goal_id
    )
    picks = await people_db.first_picks(db, user_id=user_id, company_ids=ids, goal_id=goal_id)
    profile = await find_snapshot(db, user_id=user_id)
    rated = await match_ratings_service.by_role(db, user_id=user_id, goal_id=goal_id)

    found: list[tuple[Company, CompanyInsights]] = []
    for company in companies:
        latest = CompanyDossier.model_validate(raw[company.id]) if company.id in raw else None
        rules = taught.at(company.id)
        found.append((company, company_insights.insights(company, latest, profile, rules)))

    steps = sorted(
        (_step(company, insight, picks.get(company.id), rated) for company, insight in found),
        key=_rank,
        reverse=True,
    )
    own = {skill_key(skill) for skill in (profile.skills if profile else [])}
    return OverviewInsights(
        next_steps=steps[:_NEXT_STEPS],
        companies_considered=len(companies),
        companies_with_fit=sum(1 for _, insight in found if insight.fitting),
        fitting_roles=sum(len(insight.fitting) for _, insight in found),
        contacts_ready=len(picks),
        contacts_with_email=sum(1 for pick in picks.values() if pick.email),
        hiring=_hiring(found),
        skills=_skills_in_demand(found, own),
    )


def _hiring(found: list[tuple[Company, CompanyInsights]]) -> list[HiringPoint]:
    points = [
        HiringPoint(
            company_id=company.id,
            domain=company.domain,
            homepage_title=company.homepage_title,
            new_roles_30d=insight.new_roles_30d,
            open_roles=company.open_roles,
        )
        for company, insight in found
        if insight.new_roles_30d
    ]
    points.sort(key=lambda point: (-point.new_roles_30d, point.domain))
    return points[:_HIRING_SHOWN]


def _skills_in_demand(
    found: list[tuple[Company, CompanyInsights]], own: set[str]
) -> list[SkillDemand]:
    """How many of the roles that fit the person name each skill."""
    counts: dict[str, int] = {}
    names: dict[str, str] = {}
    for _, insight in found:
        for role in insight.fitting:
            for key, name in {skill_key(s): s for s in role.skills}.items():
                counts[key] = counts.get(key, 0) + 1
                names.setdefault(key, name)
    ranked = sorted(counts.items(), key=lambda item: (-item[1], names[item[0]]))
    return [
        SkillDemand(skill=names[key], roles=count, have=key in own)
        for key, count in ranked[:_SKILLS_SHOWN]
    ]


def _step(
    company: Company,
    found: CompanyInsights,
    pick: Person | None,
    rated: dict[tuple[UUID, str], RatingOut],
) -> NextStep:
    role = found.fitting[0] if found.fitting else None
    skills = found.skill_match
    return NextStep(
        company_id=company.id,
        domain=company.domain,
        homepage_title=company.homepage_title,
        logo_url=company.logo_url,
        stage=company.stage,
        role_title=role.title if role else company.matched_role_title,
        role_url=role.url if role else company.matched_role_url,
        role_key=role.key if role else None,
        role_rating=rated.get((company.id, role.key)) if role else None,
        fit_reason=role.reason if role else None,
        match_score=found.score.score if found.score else None,
        match_band=found.score.band if found.score else None,
        fitting_roles=len(found.fitting),
        skills_matched=len(skills.matched) if skills else None,
        skills_total=len(skills.matched) + len(skills.missing) if skills else None,
        new_roles_30d=found.new_roles_30d,
        contact=(
            NextStepContact(
                person_id=pick.id,
                name=pick.name,
                title=pick.title,
                has_email=bool(pick.email),
                reason=pick.contact_reason,
            )
            if pick
            else None
        ),
        action=_action(company, pick, found),
    )


def _action(company: Company, pick: Person | None, found: CompanyInsights) -> str:
    if company.stage != CompanyStage.researched.value:
        return f"Follow up with {pick.name}" if pick else "Follow up"
    if pick:
        return f"Write to {pick.name}"
    if found.search_title:
        return f"Find a {found.search_title}"
    return "Find who to contact"


def _rank(step: NextStep) -> tuple[int, int, bool]:
    """The best match first (no fitting role scores lowest), then how fast
    the company is hiring, then a contact ready to write to."""
    return (step.match_score or -1, step.new_roles_30d, step.contact is not None)


async def steps_by_company(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, companies: list[Company]
) -> dict[UUID, NextStep]:
    """The same next step the Overview shows, for exactly these companies."""
    ids = [company.id for company in companies]
    taught = await match_ratings_service.taught(db, user_id=user_id, goal_id=goal_id)
    raw = await research_run_db.latest_raw_by_company(
        db, user_id=user_id, company_ids=ids, goal_id=goal_id
    )
    picks = await people_db.first_picks(db, user_id=user_id, company_ids=ids, goal_id=goal_id)
    profile = await find_snapshot(db, user_id=user_id)
    rated = await match_ratings_service.by_role(db, user_id=user_id, goal_id=goal_id)
    steps: dict[UUID, NextStep] = {}
    for company in companies:
        latest = CompanyDossier.model_validate(raw[company.id]) if company.id in raw else None
        insight = company_insights.insights(company, latest, profile, taught.at(company.id))
        steps[company.id] = _step(company, insight, picks.get(company.id), rated)
    return steps
