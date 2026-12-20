"""Readiness for a job seeker's search, from the saved profile.

The profile is the one source of truth: a resume parsed at onboarding, the
signup lookup, the profile form and the answers saved here all land in it, so
readiness and the next questions are always worked out from what it holds now.
This module changes no other service: it reads the profile and writes it the
way the profile form does, through the profiles db layer.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.db import profiles as profiles_db
from app.models.profile import Profile
from app.pipelines.job_seeker.core.questions import background_of, select_questions
from app.pipelines.job_seeker.core.readiness import Assessment, Gap, Links, assess
from app.pipelines.job_seeker.schemas.readiness import (
    FieldOut,
    GapOut,
    OptionOut,
    QuestionAnswers,
    QuestionOut,
    ReadinessOut,
)
from app.pipelines.state import ProfileSnapshot
from app.services import match_fit
from app.services import profile as profile_service
from app.services.career_fields import FIELDS, SHIFT_LABELS, Field, field_of

NEXT_ACTIONS = 3

_PROFILE_REQUIRED = AppError(
    "profile_required",
    "Save your profile before answering questions.",
    status_code=409,
)


def _gap_out(gap: Gap) -> GapOut:
    return GapOut(key=gap.key, action=gap.action, tier=gap.tier, points=gap.points, text=gap.text)


def _certificates(profile: Profile | None) -> list[object]:
    return list((profile.resume_parsed_json or {}).get("certificates") or []) if profile else []


def _links(profile: Profile | None) -> Links:
    if profile is None:
        return Links()
    return Links(
        github_url=profile.github_url,
        linkedin_url=profile.linkedin_url,
        portfolio_url=profile.portfolio_url,
    )


_FIELD_OPTIONS = [OptionOut(value=field.key, label=field.label) for field in FIELDS]
_SHIFT_OPTIONS = [
    OptionOut(value=shift.value, label=label) for shift, label in SHIFT_LABELS.items()
]


def _field_out(field: Field | None, chosen: bool) -> FieldOut | None:
    if field is None:
        return None
    return FieldOut(
        key=field.key,
        label=field.label,
        source="chosen" if chosen else "detected",
        specialties=list(field.specialties),
        asks_shifts=field.shifts,
        proof=field.proof,
    )


def build(
    snapshot: ProfileSnapshot, links: Links, certificates: list[object]
) -> tuple[Assessment, ReadinessOut]:
    years = match_fit.experience_years(snapshot)
    field, chosen = field_of(snapshot)
    assessment = assess(snapshot, links, years=years, field=field, certificates=certificates)
    gaps = [_gap_out(gap) for gap in assessment.gaps]
    questions = select_questions(assessment, snapshot, links)
    return assessment, ReadinessOut(
        score=assessment.score,
        level=assessment.level,
        ready_to_search=assessment.ready_to_search,
        background=background_of(snapshot, links),
        gaps=gaps,
        next_actions=gaps[:NEXT_ACTIONS],
        questions=[
            QuestionOut(
                id=q.id,
                kind=q.kind,
                prompt=q.prompt,
                fills=list(q.fills),
                required=q.required,
                suggestions=list(q.suggestions),
                options=[OptionOut(value=value, label=label) for value, label in q.options],
                placeholder=q.placeholder,
                where_hint=q.where_hint,
            )
            for q in questions
        ],
        field=_field_out(field, chosen),
        field_options=_FIELD_OPTIONS,
        shift_options=_SHIFT_OPTIONS,
    )


async def get_readiness(db: AsyncSession, *, user_id: UUID) -> ReadinessOut:
    """A person with no profile yet is simply not ready: every gap, every
    question. Nothing is created by asking."""
    profile = await profiles_db.get_profile_by_user_id(db, user_id=user_id)
    snapshot = profile_service.snapshot(profile) if profile else ProfileSnapshot()
    return build(snapshot, _links(profile), _certificates(profile))[1]


def _values(profile: Profile, answers: QuestionAnswers) -> dict[str, Any]:
    """The profile columns the given answers change, and only those."""
    values: dict[str, Any] = {}
    if answers.roles is not None:
        values["target_roles"] = answers.roles
    if answers.where is not None:
        values["work_preference"] = [p.value for p in answers.where.work_preference]
        values["regions"] = [r.value for r in answers.where.regions]
        if answers.where.location is not None:
            values["location"] = answers.where.location
    if answers.years is not None and answers.years != profile.stated_years:
        values["stated_years"] = answers.years
        values["stated_years_at"] = datetime.now(UTC)
    if answers.excluded_places is not None:
        values["excluded_places"] = answers.excluded_places
    if "field" in answers.model_fields_set:
        values["career_field"] = answers.field
    if answers.specialties is not None:
        values["specialties"] = answers.specialties
    if answers.shifts is not None:
        values["shifts"] = [shift.value for shift in answers.shifts]
    if answers.portfolio_url is not None:
        values["portfolio_url"] = answers.portfolio_url
    resume = dict(profile.resume_parsed_json or {})
    if answers.skills is not None:
        kept = [s for s in resume.get("skills") or [] if isinstance(s, str)]
        for skill in answers.skills:
            if skill.lower() not in (k.lower() for k in kept):
                kept.append(skill)
        resume["skills"] = kept
    if answers.credentials is not None:
        resume["certificates"] = _with_credentials(resume.get("certificates") or [], answers)
    if answers.skills is not None or answers.credentials is not None:
        values["resume_parsed_json"] = resume
    return values


def _with_credentials(stored: list[Any], answers: QuestionAnswers) -> list[dict[str, Any]]:
    """Licences join the resume's certificates; the where is the issuer. One
    already there by name gets the new where rather than a second entry."""
    kept = [dict(entry) for entry in stored if isinstance(entry, dict)]
    for answer in answers.credentials or []:
        same = next(
            (c for c in kept if str(c.get("name") or "").lower() == answer.name.lower()), None
        )
        if same is None:
            kept.append({"name": answer.name, "issuer": answer.where})
        elif answer.where:
            same["issuer"] = answer.where
    return kept


async def save_answers(
    db: AsyncSession, *, user_id: UUID, answers: QuestionAnswers
) -> ReadinessOut:
    """Saves what was answered and returns readiness as it is now, so the next
    questions already account for it. An answer can be partial: the rest is
    asked again, or not, as the profile now stands."""
    profile = await profiles_db.get_profile_by_user_id(db, user_id=user_id)
    if profile is None:
        raise _PROFILE_REQUIRED
    values = _values(profile, answers)
    if values:
        updated = await profiles_db.update_profile_fields(db, user_id=user_id, values=values)
        if updated is None:
            raise _PROFILE_REQUIRED
        profile = updated
    return build(profile_service.snapshot(profile), _links(profile), _certificates(profile))[1]
