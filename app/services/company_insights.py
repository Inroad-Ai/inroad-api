"""What a company means for this person, from research already saved: how
their skills meet the role's, and the team the role sits in. Computed on
read, so a profile change shows at once; nothing here fetches."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from app.models.company import Company
from app.pipelines.state import ProfileSnapshot
from app.schemas.dossier import CompanyDossier, Person, RolePosting
from app.services import contact_picker, contacts, match_score, role_fit
from app.services.match_score import CompanyScore
from app.services.preference_fit import NO_RULES, RoleRules
from app.utils.skills import skill_key

MAX_SHOWN = 10
_CLOSED = "not_seen_in_latest_scan"


@dataclass(frozen=True)
class SkillMatch:
    role_title: str | None
    matched: list[str]
    missing: list[str]
    # "posting" when the role's own posting named them, else "company".
    basis: str


@dataclass(frozen=True)
class CompanyInsights:
    """Everything a company's research means for one person, computed once
    for its page and for the Overview."""

    fitting: list[role_fit.FittingRole]
    skill_match: SkillMatch | None
    role_team: RoleTeam | None
    search_title: str | None
    new_roles_30d: int
    score: CompanyScore | None = None
    # Open postings left out of `fitting` for their age.
    old_roles: int = 0


@dataclass(frozen=True)
class RoleTeam:
    role_title: str
    department: str | None
    reports_to: str | None
    team_size: int


def target_posting(
    role: str | None, matched_url: str | None, postings: list[RolePosting]
) -> RolePosting | None:
    if matched_url:
        exact = next((p for p in postings if p.url == matched_url), None)
        if exact is not None:
            return exact
    return contact_picker.posting_for(role, postings) if role else None


def skill_match(
    profile: ProfileSnapshot, posting: RolePosting | None, company_stack: list[str]
) -> SkillMatch | None:
    """The role's own skills when its posting names some, else the company's
    stack. None when there is nothing to compare or the person lists no skills."""
    wanted, basis = (
        (posting.skills, "posting") if posting and posting.skills else (company_stack, "company")
    )
    wanted = _distinct(wanted)
    own = {skill_key(skill) for skill in profile.skills}
    if not wanted or not own:
        return None
    matched = [skill for skill in wanted if skill_key(skill) in own]
    missing = [skill for skill in wanted if skill_key(skill) not in own]
    return SkillMatch(
        role_title=posting.title if posting and basis == "posting" else None,
        matched=matched[:MAX_SHOWN],
        missing=missing[:MAX_SHOWN],
        basis=basis,
    )


def role_team(
    role: str | None, posting: RolePosting | None, people: list[Person]
) -> RoleTeam | None:
    """The team named by the posting, who it reports to, and how many people
    the company's own pages list in that function. None when the posting
    says nothing beyond its title."""
    if posting is None:
        return None
    reports_to = next(
        (c.name or c.title for c in posting.contacts if c.relation == "reports_to"), None
    )
    department = contact_picker.department(role or posting.title)
    team_size = sum(1 for p in people if contact_picker.in_department(p.title, department))
    if not (posting.department or reports_to or team_size):
        return None
    return RoleTeam(
        role_title=posting.title,
        department=posting.department,
        reports_to=reports_to,
        team_size=team_size,
    )


def _distinct(skills: list[str]) -> list[str]:
    seen: set[str] = set()
    kept = []
    for skill in skills:
        if skill.strip() and skill_key(skill) not in seen:
            seen.add(skill_key(skill))
            kept.append(skill.strip())
    return kept


def insights(
    company: Company,
    latest: CompanyDossier | None,
    profile: ProfileSnapshot | None,
    rules: RoleRules = NO_RULES,
) -> CompanyInsights:
    postings = latest.hiring.role_postings if latest and latest.hiring else []
    role = contacts.target_role(company.matched_role_title, profile, postings)
    # Skills are compared with a role of a kind the person targets, else with
    # the company's stack: never with an unrelated role sharing a word.
    kin = role_fit.of_targeted_kind(profile, postings) if profile else postings
    posting = target_posting(role, company.matched_role_url, kin)
    stack = latest.profile.tech_stack if latest and latest.profile else []
    fitting = role_fit.fitting_roles(profile, postings, rules) if profile else []
    best = fitting[0] if fitting else None
    return CompanyInsights(
        fitting=fitting,
        skill_match=skill_match(profile, posting, stack) if profile else None,
        role_team=role_team(
            role, posting, latest.people.people if latest and latest.people else []
        ),
        search_title=contacts.search_title(company, latest, profile),
        new_roles_30d=new_roles(postings),
        old_roles=role_fit.old_roles(postings),
        score=match_score.score_company(
            match_score.person(profile),
            best.match if best else None,
            best.title if best else None,
            len(fitting),
            stack,
        )
        if profile
        else None,
    )


def new_roles(postings: list[RolePosting], *, days: int = 30) -> int:
    """Open roles the board says were posted in the last `days`."""
    since = datetime.now(UTC) - timedelta(days=days)
    return sum(
        1
        for p in postings
        if p.posted_at is not None and p.posted_at >= since and p.availability != _CLOSED
    )
