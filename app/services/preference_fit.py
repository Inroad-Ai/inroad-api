"""What the person's ratings rule out or bring forward. Pure: the rules come
in already loaded (services/match_ratings.py), a role's facts come in, a
verdict comes out.

Two kinds of rule. The person's own verdicts apply at once: a role or a
company they passed on is not shown again. What inroad-intelligence learned
from many ratings ("fewer PHP roles", "fewer senior roles") applies to every
role, including ones never rated."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from app.schemas.sourcing import SourcingDiscoveredPosting
from app.services import match_fit
from app.utils.skills import skill_key

_ABOVE = {-1: frozenset({"senior", "staff"}), 1: frozenset({"junior"})}
# Match-score points. Learned preferences move a role a little; they never
# outrank the person's own good-fit verdict on that exact role.
_LIKED_ROLE = 15
_PER_PATTERN = 5
_MAX_PATTERNS = 2


@dataclass(frozen=True)
class Adjustment:
    """Match-score points from the person's ratings, and why."""

    points: int = 0
    reason: str | None = None


NO_ADJUSTMENT = Adjustment()


@dataclass(frozen=True)
class RoleFacts:
    """What a rating records about a role, and what the rules read."""

    title: str
    family: str | None
    skills: tuple[str, ...]
    country: str | None
    workplace: str | None
    level: str


def facts(posting: SourcingDiscoveredPosting) -> RoleFacts:
    return RoleFacts(
        title=posting.title,
        family=match_fit.primary_family(posting.title),
        skills=tuple(posting.skills),
        country=posting.country.upper() if posting.country else None,
        workplace=posting.workplace_type,
        level=match_fit.level(posting.title),
    )


def _names(title: str, skill: str) -> bool:
    return re.search(rf"(?<![\w+#.]){re.escape(skill)}(?![\w+#])", title, re.I) is not None


@dataclass(frozen=True)
class Learned:
    avoid_skills: frozenset[str] = frozenset()
    avoid_families: frozenset[str] = frozenset()
    avoid_countries: frozenset[str] = frozenset()
    avoid_workplaces: frozenset[str] = frozenset()
    prefer_families: frozenset[str] = frozenset()
    prefer_skills: frozenset[str] = frozenset()
    # -1: fewer senior and staff roles; 1: fewer junior roles.
    level_shift: int = 0

    @classmethod
    def from_preferences(cls, data: Mapping[str, Any] | None) -> Learned:
        """intelligence's preferences, as rating_syncs keeps them."""
        if not data:
            return cls()

        def values(name: str, key=lambda value: value) -> frozenset[str]:
            return frozenset(key(item["value"]) for item in data.get(name) or [])

        return cls(
            avoid_skills=values("avoid_skills", skill_key),
            avoid_families=values("avoid_families"),
            avoid_countries=values("avoid_countries"),
            avoid_workplaces=values("avoid_workplaces"),
            prefer_families=values("prefer_families"),
            prefer_skills=values("prefer_skills", skill_key),
            level_shift=int(data.get("level_shift") or 0),
        )

    def rules_out(self, role: RoleFacts) -> bool:
        """An avoided skill hides a role only when its title names it ("PHP
        Developer"): a posting lists many skills, most of them incidental."""
        return bool(
            any(_names(role.title, skill) for skill in self.avoid_skills)
            or role.family in self.avoid_families
            or role.country in self.avoid_countries
            or role.workplace in self.avoid_workplaces
            or role.level in _ABOVE.get(self.level_shift, frozenset())
        )

    def adjust(self, role: RoleFacts) -> Adjustment:
        """Liked families and skills move a role up; avoided skills it only
        lists move it down."""
        liked = [s for s in role.skills if skill_key(s) in self.prefer_skills][:_MAX_PATTERNS]
        avoided = [s for s in role.skills if skill_key(s) in self.avoid_skills][:_MAX_PATTERNS]
        family = role.family in self.prefer_families
        points = _PER_PATTERN * (int(family) + len(liked) - len(avoided))
        reasons = []
        if family or liked:
            reasons.append("Similar to roles you rated a good fit")
        if avoided:
            reasons.append(f"Asks for {', '.join(avoided)}, which you passed on")
        return Adjustment(points, ". ".join(reasons) or None)


@dataclass(frozen=True)
class RoleRules:
    """The rules for one company's roles."""

    learned: Learned = field(default_factory=Learned)
    passed: frozenset[str] = frozenset()
    liked: frozenset[str] = frozenset()

    def shows(self, key: str, role: RoleFacts) -> bool:
        """A role the person liked stays whatever was learned since."""
        if key in self.liked:
            return True
        return key not in self.passed and not self.learned.rules_out(role)

    def adjust(self, key: str, role: RoleFacts) -> Adjustment:
        if key in self.liked:
            return Adjustment(_LIKED_ROLE, "You marked it a good fit")
        return self.learned.adjust(role)


NO_RULES = RoleRules()


@dataclass(frozen=True)
class Taught:
    """Everything the person's ratings say, for all their companies."""

    learned: Learned = field(default_factory=Learned)
    passed_companies: frozenset[UUID] = frozenset()
    passed_roles: frozenset[tuple[UUID, str]] = frozenset()
    liked_roles: frozenset[tuple[UUID, str]] = frozenset()

    def passed_on(self, company_id: UUID) -> bool:
        return company_id in self.passed_companies

    def at(self, company_id: UUID) -> RoleRules:
        return RoleRules(
            learned=self.learned,
            passed=frozenset(key for cid, key in self.passed_roles if cid == company_id),
            liked=frozenset(key for cid, key in self.liked_roles if cid == company_id),
        )
