"""How ready a job seeker's profile is to be searched, as pure rules.

Readiness is worked out from what the match code actually reads (see
services/match_discovery.py, match_fit.py and match_score.py) and from what
employers in the person's field check first (services/career_fields.py):

- Required: target roles, a work preference, and a place. The search cannot be
  built without them.
- Sharpens: skills, years of experience, the field itself, and per field a
  licence, a specialty or a portfolio. They change which openings are kept,
  how they rank, and whether an employer will look twice.
- Strengthens: projects, a summary, education, shifts and public links.

A fact that does not apply to a person (a licence for a developer, GitHub for
a nurse, regions for someone who does not relocate) is left out of their
total, so being spared a question never counts as an answer.

Nothing here reads the database or the network. The points are a first
version: they are tuned against the matching eval, not argued.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum

from app.pipelines.state import ProfileSnapshot
from app.services.career_fields import Field, Proof, holds_licence

# Work preferences that need a place the person lives in (the posting's
# country is compared with theirs). Relocation needs the regions instead.
_NEEDS_LOCATION = frozenset({"remote", "onsite", "hybrid"})
MIN_SKILLS = 3

POINTS: dict[str, int] = {
    "roles": 25,
    "work_preference": 10,
    "location": 10,
    "regions": 5,
    "skills": 10,
    "years": 10,
    "field": 5,
    "credentials": 10,
    "specialty": 6,
    "projects": 6,
    "summary": 6,
    "education": 6,
    "shifts": 4,
    "github": 5,
    "linkedin": 4,
    "portfolio": 3,
}
# Where the work itself is the proof (design, architecture), a portfolio
# weighs like a licence does elsewhere.
PORTFOLIO_AS_PROOF = 10

BASIC_BELOW = 60
GOOD_BELOW = 85


class Tier(StrEnum):
    required = "required"
    sharpens = "sharpens"
    strengthens = "strengthens"


class Level(StrEnum):
    not_ready = "not_ready"
    basic = "basic"
    good = "good"
    strong = "strong"


@dataclass(frozen=True)
class Links:
    github_url: str | None = None
    linkedin_url: str | None = None
    portfolio_url: str | None = None


@dataclass(frozen=True)
class Gap:
    """One thing the profile lacks, what it costs the search, and the profile
    action that fixes it (the same codes the web's nudges use)."""

    key: str
    action: str
    tier: Tier
    points: int
    text: str


@dataclass(frozen=True)
class Assessment:
    score: int
    level: Level
    ready_to_search: bool
    gaps: tuple[Gap, ...]
    field: Field | None = None

    def has_gap(self, key: str) -> bool:
        return any(gap.key == key for gap in self.gaps)


@dataclass(frozen=True)
class _Fact:
    key: str
    action: str
    tier: Tier
    points: int
    text: str
    share: float


_TIER_ORDER = {Tier.required: 0, Tier.sharpens: 1, Tier.strengthens: 2}


def _blank(value: str | None) -> bool:
    return not (value or "").strip()


def _has(value: bool) -> float:
    return 1.0 if value else 0.0


def _facts(
    profile: ProfileSnapshot,
    links: Links,
    years: float | None,
    field: Field | None,
    certificates: Sequence[object],
) -> list[_Fact]:
    preferences = {p.lower() for p in profile.work_preference}
    has_roles = any(r.strip() for r in profile.target_roles)
    skills = len([s for s in profile.skills if s.strip()])

    def fact(key: str, action: str, tier: Tier, text: str, share: float, points: int = 0):
        return _Fact(key, action, tier, points or POINTS[key], text, share)

    facts = [
        fact(
            "roles",
            "add_role",
            Tier.required,
            "Add the job titles you want, so we know what to search for.",
            _has(has_roles),
        ),
        fact(
            "work_preference",
            "set_work_preference",
            Tier.required,
            "Say how you want to work (remote, hybrid, onsite or relocating), "
            "so openings are checked against it.",
            _has(bool(preferences)),
        ),
    ]
    # A person who only relocates does not need a current place for the
    # search; the regions they name do that job.
    if preferences & _NEEDS_LOCATION or not preferences:
        facts.append(
            fact(
                "location",
                "set_location",
                Tier.required,
                "Add where you live, so we can tell which openings you can take.",
                _has(not _blank(profile.location)),
            )
        )
    if "relocation" in preferences:
        facts.append(
            fact(
                "regions",
                "set_regions",
                Tier.required,
                "Pick where you would move to, so relocation openings are searched there.",
                _has(bool(profile.regions)),
            )
        )
    facts += [
        fact(
            "skills",
            "add_skills",
            Tier.sharpens,
            "Add your main skills, so openings are checked against what you can do.",
            min(skills, MIN_SKILLS) / MIN_SKILLS,
        ),
        fact(
            "years",
            "state_years",
            Tier.sharpens,
            "Add your years of experience or dated jobs, so you are not shown roles "
            "far above or below your level.",
            _has(years is not None),
        ),
    ]
    # Asked only once there are titles to read it from, and none matched.
    if has_roles:
        facts.append(
            fact(
                "field",
                "choose_field",
                Tier.sharpens,
                "Pick your field, so we ask for what employers in it check.",
                _has(field is not None),
            )
        )
    if field and field.credential and field.credential.expected:
        facts.append(
            fact(
                "credentials",
                "add_credentials",
                Tier.sharpens,
                f"Add your licence or registration and where it is valid. Employers in "
                f"{field.label.lower()} check it first.",
                _has(holds_licence(field, certificates)),
            )
        )
    if field and field.specialties:
        facts.append(
            fact(
                "specialty",
                "add_specialty",
                Tier.sharpens,
                "Add your specialty, so openings in your area rank first.",
                _has(bool(profile.specialties)),
            )
        )
    # Projects are proof only where work can be shown (code, designs, research).
    if field is None or field.proof is not Proof.none:
        facts.append(
            fact(
                "projects",
                "add_projects",
                Tier.strengthens,
                "Add a project or two. They show what you have done and sharpen the match.",
                _has(bool(profile.projects)),
            )
        )
    facts += [
        fact(
            "summary",
            "add_summary",
            Tier.strengthens,
            "Add a short summary, so your profile and resume say who you are.",
            _has(not _blank(profile.summary)),
        ),
        fact(
            "education",
            "add_education",
            Tier.strengthens,
            "Add your education, so your resume is complete.",
            _has(bool(profile.education)),
        ),
    ]
    if field and field.shifts:
        facts.append(
            fact(
                "shifts",
                "set_shifts",
                Tier.strengthens,
                "Say which shifts you can work, so openings are checked against them.",
                _has(bool(profile.shifts)),
            )
        )
    # A GitHub profile says something only about technical work: a nurse or
    # an accountant is never asked for one.
    if field and field.proof is Proof.github:
        facts.append(
            fact(
                "github",
                "add_github",
                Tier.strengthens,
                "Link your GitHub, so we can find skills and projects that you can approve.",
                _has(not _blank(links.github_url)),
            )
        )
    facts.append(
        fact(
            "linkedin",
            "add_linkedin",
            Tier.strengthens,
            "Add your LinkedIn link, so your profile points to your work history.",
            _has(not _blank(links.linkedin_url)),
        )
    )
    as_proof = field is not None and field.proof is Proof.portfolio
    facts.append(
        fact(
            "portfolio",
            "add_portfolio",
            Tier.sharpens if as_proof else Tier.strengthens,
            f"Add a link to your work. In {field.label.lower()} people are hired on it."
            if as_proof and field
            else "Add your portfolio or website, so people who read your profile see your work.",
            _has(not _blank(links.portfolio_url)),
            PORTFOLIO_AS_PROOF if as_proof else 0,
        )
    )
    return facts


def assess(
    profile: ProfileSnapshot,
    links: Links,
    *,
    years: float | None,
    field: Field | None,
    certificates: Sequence[object] = (),
) -> Assessment:
    """`years` is match_fit.experience_years(profile) and `field` the picked
    or detected field, worked out by the caller. `certificates` are the
    resume's, kept out of the snapshot because goals copy it and their intent
    leaves this service."""
    facts = _facts(profile, links, years, field, certificates)
    possible = sum(f.points for f in facts)
    got = sum(f.points * f.share for f in facts)
    gaps = [
        Gap(f.key, f.action, f.tier, round(f.points * (1.0 - f.share)), f.text)
        for f in facts
        if f.share < 1.0
    ]
    score = round(100 * got / possible)
    gaps.sort(key=lambda gap: (_TIER_ORDER[gap.tier], -gap.points))
    ready = not any(gap.tier is Tier.required for gap in gaps)
    if not ready:
        level = Level.not_ready
    elif score < BASIC_BELOW:
        level = Level.basic
    elif score < GOOD_BELOW:
        level = Level.good
    else:
        level = Level.strong
    return Assessment(
        score=score, level=level, ready_to_search=ready, gaps=tuple(gaps), field=field
    )
