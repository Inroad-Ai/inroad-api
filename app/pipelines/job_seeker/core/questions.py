"""Which questions to ask a new job seeker, as pure rules.

The questions depend on what we already know about the person, in three cases:

- resume: we read a background (jobs, education or projects). The questions
  confirm and build on it ("Your resume shows Backend Engineer. Which roles do
  you want next?") and ask only for what a resume cannot say, above all where
  and how they can work.
- links: no background, but a GitHub, LinkedIn or website link. We offer to
  read a resume, and ask the basics.
- none: nothing yet. The first question offers to import a resume or a link,
  because that answers most of the rest, then the basics are asked.

At most MAX_QUESTIONS data questions, picked from the gaps the assessment
found: the required facts first, then the field (when no title told us), then
what the person's field asks about in the order a recruiter in it would ask
(services/career_fields.py: a nurse's licence before their years, a
designer's portfolio before their skills). The import offer comes before them
and does not count toward the limit. A question is never asked for something
the profile already holds, and a person with a full profile is asked nothing.

The one optional question (places to leave out) only appears when there is
room and the person would be shown roles abroad.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from enum import StrEnum

from app.pipelines.job_seeker.core.readiness import Assessment, Links
from app.pipelines.state import ProfileSnapshot
from app.services.career_fields import FIELDS, SHIFT_LABELS, Field, Proof

MAX_QUESTIONS = 3


class Background(StrEnum):
    """What we already know about the person, which decides how we ask."""

    resume = "resume"
    links = "links"
    none = "none"


class QuestionKind(StrEnum):
    import_ = "import"
    titles = "titles"
    where = "where"
    years = "years"
    skills = "skills"
    field = "field"
    credentials = "credentials"
    specialty = "specialty"
    portfolio = "portfolio"
    shifts = "shifts"
    leave_out = "leave_out"


@dataclass(frozen=True)
class Question:
    id: str
    kind: QuestionKind
    prompt: str
    # The facts this answer fills in, so the web can show what it is for.
    fills: tuple[str, ...]
    required: bool
    # Answers the profile already hints at (past job titles from a resume), so
    # the person can tap instead of type. Never an answer taken for them.
    suggestions: tuple[str, ...] = ()
    # Fixed choices as (value, label): the person taps, nothing to type.
    options: tuple[tuple[str, str], ...] = ()
    placeholder: str | None = None
    # Credentials only: what to write as where the licence is valid.
    where_hint: str | None = None


_TITLES = Question(
    id="titles",
    kind=QuestionKind.titles,
    prompt="Which job titles are you after?",
    fills=("roles",),
    required=True,
)
_WHERE = Question(
    id="where",
    kind=QuestionKind.where,
    prompt="Where can you work, and how?",
    fills=("work_preference", "location", "regions"),
    required=True,
)
_YEARS = Question(
    id="years",
    kind=QuestionKind.years,
    prompt="How many years have you worked in this field?",
    fills=("years",),
    required=False,
)
_SKILLS = Question(
    id="skills",
    kind=QuestionKind.skills,
    prompt="What are your top skills for these roles?",
    fills=("skills",),
    required=False,
)
_LEAVE_OUT = Question(
    id="leave_out",
    kind=QuestionKind.leave_out,
    prompt="Are there places you never want to work in?",
    fills=("excluded_places",),
    required=False,
)

_FIELD = Question(
    id="field",
    kind=QuestionKind.field,
    prompt="Which field do you work in?",
    fills=("field",),
    required=False,
    options=tuple((field.key, field.label) for field in FIELDS),
)
_SHIFTS = Question(
    id="shifts",
    kind=QuestionKind.shifts,
    prompt="Which shifts can you work?",
    fills=("shifts",),
    required=False,
    options=tuple((shift.value, label) for shift, label in SHIFT_LABELS.items()),
)

_IMPORT = Question(
    id="import",
    kind=QuestionKind.import_,
    prompt="Have a resume? Add it and we will fill in most of the rest.",
    fills=("roles", "skills", "years"),
    required=False,
)

_WHERE_GAPS = ("work_preference", "location", "regions")


def background_of(profile: ProfileSnapshot, links: Links) -> Background:
    if profile.work_history or profile.education or profile.projects:
        return Background.resume
    if any(
        (url or "").strip() for url in (links.github_url, links.linkedin_url, links.portfolio_url)
    ):
        return Background.links
    return Background.none


def _shows_roles_abroad(profile: ProfileSnapshot) -> bool:
    preferences = {p.lower() for p in profile.work_preference}
    return "relocation" in preferences or "worldwide" in profile.regions


MAX_SUGGESTIONS = 4


def _past_titles(profile: ProfileSnapshot) -> tuple[str, ...]:
    """Job titles from the work history, in its order, without repeats."""
    seen: list[str] = []
    for entry in profile.work_history:
        title = " ".join(str(entry.get("title") or "").split())
        if title and title.lower() not in (t.lower() for t in seen):
            seen.append(title)
    return tuple(seen[:MAX_SUGGESTIONS])


def _years_question(profile: ProfileSnapshot) -> Question:
    # Years are asked for only when there is nothing to work them out from.
    prompt = (
        "We could not work your experience out from your resume's dates. "
        "How many years have you worked in this field?"
        if profile.work_history
        else _YEARS.prompt
    )
    return replace(_YEARS, prompt=prompt)


def _skills_question(
    profile: ProfileSnapshot, background: Background, field: Field | None
) -> Question:
    found = len([skill for skill in profile.skills if skill.strip()])
    prompt = (
        f"We found {found} skill{'s' if found != 1 else ''} in your resume. "
        "What else are you strongest at for these roles?"
        if background is Background.resume and found
        else _SKILLS.prompt
    )
    return replace(_SKILLS, prompt=prompt, placeholder=field.skill_example if field else None)


def _field_question(key: str, field: Field) -> Question | None:
    if key == "credentials" and field.credential:
        return Question(
            id="credentials",
            kind=QuestionKind.credentials,
            prompt=field.credential.prompt,
            fills=("credentials",),
            required=False,
            suggestions=field.credential.examples,
            where_hint=field.credential.where_hint,
        )
    if key == "specialty" and field.specialties:
        return Question(
            id="specialty",
            kind=QuestionKind.specialty,
            prompt=field.specialty_prompt,
            fills=("specialty",),
            required=False,
            options=tuple((name, name) for name in field.specialties),
        )
    if key == "portfolio" and field.proof is Proof.portfolio:
        return Question(
            id="portfolio",
            kind=QuestionKind.portfolio,
            prompt="Where can employers see your work?",
            fills=("portfolio",),
            required=False,
            placeholder="Link to your portfolio, Behance or website",
        )
    if key == "shifts" and field.shifts:
        return _SHIFTS
    return None


def select_questions(
    assessment: Assessment,
    profile: ProfileSnapshot,
    links: Links,
    *,
    limit: int = MAX_QUESTIONS,
) -> list[Question]:
    """Recomputed from the profile as it is now, so each answer (or a resume
    uploaded meanwhile) changes what is asked next, and how."""
    background = background_of(profile, links)
    field = assessment.field
    titles = _past_titles(profile)
    chosen: list[Question] = []
    if assessment.has_gap("roles"):
        prompt = (
            f"Your resume shows {titles[0]}. Which job titles are you after next?"
            if background is Background.resume and titles
            else _TITLES.prompt
        )
        chosen.append(replace(_TITLES, prompt=prompt, suggestions=titles))
    if any(assessment.has_gap(key) for key in _WHERE_GAPS):
        prompt = (
            "A resume does not say where you can work. Where can you work, and how?"
            if background is Background.resume
            else _WHERE.prompt
        )
        chosen.append(replace(_WHERE, prompt=prompt))
    if assessment.has_gap("field"):
        chosen.append(_FIELD)
    for key in field.asks if field else ("years", "skills"):
        if not assessment.has_gap(key):
            continue
        if key == "years":
            chosen.append(_years_question(profile))
        elif key == "skills":
            chosen.append(_skills_question(profile, background, field))
        elif field and (question := _field_question(key, field)):
            chosen.append(question)
    chosen = chosen[:limit]
    if len(chosen) < limit and _shows_roles_abroad(profile) and not profile.excluded_places:
        chosen.append(_LEAVE_OUT)
    # With no background an import answers most of the rest, so it comes first.
    # It is an offer, not a data question: it does not use up the limit.
    if background is not Background.resume and any(
        q.kind is not QuestionKind.leave_out for q in chosen
    ):
        offer = (
            "Add your resume and we will read the rest from it."
            if background is Background.links
            else _IMPORT.prompt
        )
        chosen.insert(0, replace(_IMPORT, prompt=offer))
    return chosen
