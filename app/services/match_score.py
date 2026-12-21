"""How well one open role fits the person, 0 to 100, with every part shown.
Pure and deterministic: no model call, and each point comes from a fact the
page can show. Location is not scored: match_fit already left out every
role the person cannot work in.

Skills weigh as much as the role. A skill counts most when the person's own
work shows it (a job or project names it), less when it is only listed or
only in the summary, so a long skills list does not outscore real use."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime

from app.pipelines.state import ProfileSnapshot
from app.services import match_fit
from app.services.preference_fit import NO_ADJUSTMENT, Adjustment
from app.utils.skills import ALIASES, IMPLIED_BY, skill_key

WEIGHTS = {"role": 35, "skills": 40, "level": 10, "posted": 15}
STRONG, GOOD = 75, 55
# Below this a role passed every fit check but still barely matches: never shown.
MIN_MATCH_SCORE = 40
# A skill shown in the person's work counts fully; listed or summarised only, this much.
_LISTED = 0.6
# A role the person has held, or describes themselves as, but does not target.
_DONE_BEFORE = 0.7
# A title of a family the person targets, with few words in common.
_SAME_KIND = 0.5
# A part that cannot be checked counts as this: leaving it out would let a
# posting that says less outscore one that says more.
_UNKNOWN = 0.5
# With no skills on the posting, the person's skills its text names only add
# to _UNKNOWN (what it does not name is unknown); this many add the most.
_NAMED_ENOUGH = 3
_LEVELS = ("junior", "mid", "senior", "staff")
_COMPOUND = re.compile(r"\b(full|front|back)[\s-]+(stack|end)\b")
# (days since posted, share of the points): most applications come in the
# first days, and an engineering role fills in about two months.
_FRESHNESS = ((7, 1.0), (30, 0.8), (60, 0.5), (90, 0.2))
_SPELLINGS: dict[str, set[str]] = {}
for _alias, _key in ALIASES.items():
    _SPELLINGS.setdefault(_key, set()).add(_alias)


@dataclass(frozen=True)
class Part:
    name: str
    detail: str
    # 0 to 1; None when it could not be checked (it then counts as _UNKNOWN).
    value: float | None


@dataclass(frozen=True)
class MatchScore:
    score: int
    band: str
    parts: tuple[Part, ...]
    matched: tuple[str, ...] = ()
    missing: tuple[str, ...] = ()


@dataclass(frozen=True)
class Person:
    """What scoring reads from a profile, worked out once per page."""

    targets: tuple[str, ...]
    listed: frozenset[str]
    # Lower-cased: the latest job, earlier jobs and projects, the summary.
    latest_work: str
    other_work: str
    summary: str
    # Role families the person has held or describes themselves as.
    done_before: frozenset[str]
    years: float | None


def _specialty_terms(profile: ProfileSnapshot) -> list[str]:
    """ "ICU / Critical care" is two terms a posting may use on their own."""
    return [
        part.strip() for name in profile.specialties for part in name.split("/") if part.strip()
    ]


def person(profile: ProfileSnapshot) -> Person:
    jobs = [_text(entry, "title", "description") for entry in profile.work_history]
    projects = [_text(entry, "name", "description") for entry in profile.projects]
    titles = [str(entry.get("title") or "") for entry in profile.work_history]
    summary = (profile.summary or "").lower()
    return Person(
        targets=tuple(profile.target_roles),
        listed=frozenset(
            skill_key(skill) for skill in [*profile.skills, *_specialty_terms(profile)]
        ),
        latest_work=jobs[0] if jobs else "",
        other_work=" ".join(jobs[1:] + projects),
        summary=summary,
        done_before=frozenset(
            family for text in [*titles, summary[:200]] for family in match_fit.role_families(text)
        ),
        years=match_fit.experience_years(profile),
    )


def score_role(
    who: Person,
    *,
    title: str,
    skills: list[str],
    posted_at: datetime | None,
    text: str = "",
    adjustment: Adjustment = NO_ADJUSTMENT,
    location: str | None = None,
) -> MatchScore:
    """`text` is read for the person's skills only when the posting lists none."""
    skill_part, matched, missing = _skills(who, skills, text)
    parts = [_role(who, title), skill_part, _level(who, title), _posted(posted_at)]
    base = sum(
        WEIGHTS[part.name.lower()] * (_UNKNOWN if part.value is None else part.value)
        for part in parts
    )
    score = max(0, min(100, round(base) + adjustment.points))
    shown = [*parts]
    if location:
        shown.append(Part("Location", location, 1.0))
    if adjustment.reason:
        sign = "+" if adjustment.points >= 0 else ""
        shown.append(Part("Your ratings", f"{adjustment.reason} ({sign}{adjustment.points})", None))
    return MatchScore(score, band(score), tuple(shown), tuple(matched), tuple(missing))


def closeness(title: str, targets: list[str]) -> float:
    """Share of a target role's words the title has, best target counting."""
    words = _words(title)
    return max(
        (len(words & _words(t)) / len(_words(t)) for t in targets if _words(t)),
        default=0.0,
    )


def _words(text: str) -> set[str]:
    """ "Full Stack", "full-stack" and "Fullstack" are one word here."""
    joined = _COMPOUND.sub(lambda m: m.group(1) + m.group(2), text.lower())
    return set(re.findall(r"[a-z0-9+#]+", joined))


def band(score: int) -> str:
    return "strong" if score >= STRONG else "good" if score >= GOOD else "possible"


def _role(who: Person, title: str) -> Part:
    best = max(who.targets, key=lambda target: closeness(title, [target]), default=None)
    near = closeness(title, list(who.targets))
    families = match_fit.role_families(title)
    if best and near >= 1.0:
        return Part("Role", f"Matches your target {best}", 1.0)
    if families & who.done_before and near < _DONE_BEFORE:
        return Part("Role", "A kind of role you have done before", _DONE_BEFORE)
    if best and near >= _SAME_KIND:
        return Part("Role", f"Close to your target {best}", near)
    return Part("Role", "The same kind of role as your targets", _SAME_KIND)


def _skills(who: Person, skills: list[str], text: str) -> tuple[Part, list[str], list[str]]:
    named = list(dict.fromkeys(s for s in skills if s.strip()))
    if not named:
        return _skills_in_text(who, text)
    strengths = {skill: _strength(who, skill) for skill in named}
    matched = [s for s, value in strengths.items() if value]
    missing = [s for s, value in strengths.items() if not value]
    used = sum(1 for value in strengths.values() if value == 1.0)
    detail = f"{len(matched)} of {len(named)} it asks for"
    if matched:
        detail += f", {used} shown in your work" if used else ", listed but not shown in your work"
    return Part("Skills", detail, sum(strengths.values()) / len(named)), matched, missing


def _skills_in_text(who: Person, text: str) -> tuple[Part, list[str], list[str]]:
    lowered = text.lower()
    found = sorted(k for k in who.listed if lowered and _mentions(lowered, k))
    if not found:
        return Part("Skills", "Not listed in this posting", None), [], []
    value = _UNKNOWN + (1 - _UNKNOWN) * min(len(found), _NAMED_ENOUGH) / _NAMED_ENOUGH
    return Part("Skills", f"It names {len(found)} of yours", value), found, []


def _strength(who: Person, skill: str) -> float:
    key = skill_key(skill)
    return max(_direct(who, other) for other in {key, *IMPLIED_BY.get(key, ())})


def _direct(who: Person, key: str) -> float:
    if _mentions(who.latest_work, key) or _mentions(who.other_work, key):
        return 1.0
    if key in who.listed or _mentions(who.summary, key):
        return _LISTED
    return 0.0


def _mentions(text: str, key: str) -> bool:
    if not text:
        return False
    return any(
        re.search(rf"(?<![\w+#.]){re.escape(spelling)}(?![\w+#])", text)
        for spelling in {key, *_SPELLINGS.get(key, ())}
    )


mentions = _mentions


def _level(who: Person, title: str) -> Part:
    level = match_fit.level(title)
    if who.years is None:
        return Part("Level", f"{level.capitalize()} level; your experience is not dated", None)
    expected = _expected_level(who.years)
    gap = abs(_LEVELS.index(level) - _LEVELS.index(expected))
    fits = "fits" if gap == 0 else "a step from" if gap == 1 else "far from"
    years = f"{who.years:g} years"
    return Part(
        "Level", f"{level.capitalize()} level, {fits} your {years}", (1.0, 0.5, 0.0)[min(gap, 2)]
    )


def _expected_level(years: float) -> str:
    return "junior" if years < 2 else "mid" if years < 5 else "senior" if years < 8 else "staff"


def _posted(posted_at: datetime | None, *, now: datetime | None = None) -> Part:
    if posted_at is None:
        return Part("Posted", "Date not given", None)
    days = max(0, ((now or datetime.now(UTC)) - posted_at).days)
    value = next((v for limit, v in _FRESHNESS if days <= limit), 0.0)
    return Part("Posted", "Today" if days == 0 else f"{days} days ago", value)


def _text(entry: dict, *fields: str) -> str:
    return " ".join(str(entry.get(field) or "") for field in fields).lower()


@dataclass(frozen=True)
class CompanyScore:
    score: int
    band: str
    parts: tuple[Part, ...]


def score_company(
    who: Person, best: MatchScore | None, best_title: str | None, fitting: int, stack: list[str]
) -> CompanyScore | None:
    """None when no open role fits: there is nothing to apply for."""
    if best is None or not fitting:
        return None
    known = [s for s in dict.fromkeys(stack) if _strength(who, s)]
    roles = min(fitting, 5) / 5
    parts = [
        Part("Best role", f"{best_title} ({best.score})", best.score / 100),
        Part("Roles that fit", f"{fitting} open {'role' if fitting == 1 else 'roles'}", roles),
    ]
    value = 0.7 * best.score / 100 + 0.15 * roles
    if stack:
        coverage = len(known) / len(set(stack))
        parts.append(Part("Their stack", f"You know {len(known)} of {len(set(stack))}", coverage))
        value += 0.15 * coverage
    else:
        value /= 0.85
    score = max(0, min(100, round(100 * value)))
    return CompanyScore(score, band(score), tuple(parts))
