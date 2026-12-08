"""Fit score for one Discover chip result, 0 to 100, with every part shown.
Pure and deterministic: string matching and arithmetic, no model call.

A chip result has only a title, an excerpt and maybe a date, so three parts
count: role 40%, skills 40%, freshness 20%. Find Companies has the whole
posting and scores it in match_score; the two share its role and skill
matching so a title reads the same in both."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, date, datetime

from app.schemas.discover import DiscoverResultItem, ScoreBreakdown
from app.schemas.intelligence import IntelligenceProfile
from app.services import match_score
from app.utils.skills import skill_key

WEIGHTS = {"role": 40, "skills": 40, "freshness": 20}
# This many of the person's skills named in the text earn the full skills part.
SKILLS_FOR_FULL = 3
# Freshness falls to nothing over this many days.
FRESH_DAYS = 7
# A part that cannot be checked counts as this, as in match_score.
UNKNOWN = 0.5
MAX_REASONS = 4
_SENIORITY = (
    (re.compile(r"\bprincipal\b", re.I), "Principal"),
    (re.compile(r"\bstaff\b", re.I), "Staff"),
    (re.compile(r"\b(lead|head of)\b", re.I), "Lead"),
    (re.compile(r"\b(senior|sr\.?)(?=\W|$)", re.I), "Senior"),
    (re.compile(r"\b(mid|mid-level|intermediate)\b", re.I), "Mid"),
    (re.compile(r"\b(junior|jr\.?|intern|graduate|entry[- ]level)(?=\W|$)", re.I), "Junior"),
)
_REMOTE = re.compile(r"\bremote\b", re.I)


@dataclass(frozen=True)
class ScoringMeta:
    breakdown: ScoreBreakdown
    matched_skills: list[str]
    seniority: str | None
    workplace_type: str | None


def score_chip_result(
    item: DiscoverResultItem, profile: IntelligenceProfile, *, today: date | None = None
) -> tuple[int, list[str], ScoringMeta]:
    text = f"{item.title} {item.excerpt or ''}"
    role, role_detail = _role(item.title, profile.target_roles)
    matched, skills, skills_detail = _skills(text, profile.skills)
    fresh, fresh_detail = _freshness(item.posting_date or item.event_start, today)
    parts = {"role": role, "skills": skills, "freshness": fresh}
    total = sum(
        WEIGHTS[name] * (UNKNOWN if value is None else value) for name, value in parts.items()
    )
    score = max(0, min(100, round(total)))
    meta = ScoringMeta(
        breakdown=ScoreBreakdown(
            role_score=_points(role),
            skill_score=_points(skills),
            freshness_score=_points(fresh),
            role_detail=role_detail,
            skills_detail=skills_detail,
            freshness_detail=fresh_detail,
        ),
        matched_skills=matched,
        seniority=seniority_from_title(item.title),
        workplace_type=item.workplace_type or ("remote" if _REMOTE.search(text) else None),
    )
    return score, _reasons(parts, role_detail, skills_detail, fresh_detail), meta


def seniority_from_title(title: str) -> str | None:
    """The level a title names, or None when it names none."""
    return next((label for pattern, label in _SENIORITY if pattern.search(title)), None)


def _points(value: float | None) -> int:
    return round(100 * (UNKNOWN if value is None else value))


def _role(title: str, targets: list[str]) -> tuple[float | None, str]:
    if not targets:
        return None, "No target roles on your profile"
    best = max(targets, key=lambda target: match_score.closeness(title, [target]))
    near = match_score.closeness(title, targets)
    if near >= 1.0:
        return 1.0, f"{title} matches {best}"
    if near >= 0.5:
        return near, f"Close to your target {best}"
    return near, "Not close to your target roles"


def _skills(text: str, skills: list[str]) -> tuple[list[str], float | None, str]:
    if not skills:
        return [], None, "No skills on your profile"
    lowered = text.lower()
    seen: set[str] = set()
    found: list[str] = []
    for skill in skills:
        key = skill_key(skill)
        if key not in seen and match_score.mentions(lowered, key):
            seen.add(key)
            found.append(skill)
    if not found:
        return [], 0.0, "None of your skills named"
    value = min(len(found), SKILLS_FOR_FULL) / SKILLS_FOR_FULL
    return (
        found,
        value,
        f"{len(found)} of {len(skills)} skills: {', '.join(found[:SKILLS_FOR_FULL])}",
    )


def _freshness(posted: date | None, today: date | None) -> tuple[float | None, str]:
    if posted is None:
        return None, "Date not given"
    days = max(0, ((today or datetime.now(UTC).date()) - posted).days)
    value = max(0.0, 1 - days / FRESH_DAYS)
    return value, "Posted today" if days == 0 else f"Posted {days} days ago"


def _reasons(
    parts: dict[str, float | None], role_detail: str, skills_detail: str, fresh_detail: str
) -> list[str]:
    details = {"role": role_detail, "skills": skills_detail, "freshness": fresh_detail}
    return [details[name] for name, value in parts.items() if value is not None and value >= 0.5][
        :MAX_REASONS
    ]
