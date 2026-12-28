"""Which of a researched company's open jobs fit the person, by the same
rules matching uses (match_fit): location by work preference, seniority,
role family and stack. Computed on read, so a profile change shows at once."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from app.pipelines.state import ProfileSnapshot
from app.schemas.dossier import RolePosting
from app.schemas.sourcing import SourcingDiscoveredPosting
from app.services import match_fit, match_score, preference_fit
from app.services.match_score import MatchScore, closeness
from app.services.preference_fit import NO_RULES, RoleRules

_CLOSED = "not_seen_in_latest_scan"
# Most applications come in a posting's first days and engineering roles
# fill in about two months; a posting still up after 90 is rarely still
# being filled (inroad-docs match-ratings design note, freshness).
MAX_AGE = timedelta(days=90)


@dataclass(frozen=True)
class FittingRole:
    title: str
    url: str | None
    reason: str
    key: str
    match: MatchScore
    # What the posting names, for the Overview's skills-in-demand chart.
    skills: tuple[str, ...] = ()
    posted_at: datetime | None = None


def fitting_roles(
    profile: ProfileSnapshot, postings: list[RolePosting], rules: RoleRules = NO_RULES
) -> list[FittingRole]:
    """Roles the person marked a good fit first, then the best match
    (match_score), then the closest to a target role. Roles their ratings
    rule out, and roles posted more than MAX_AGE ago, are left out; a role
    they marked a good fit stays."""
    who = match_score.person(profile)
    ranked: list[tuple[float, FittingRole]] = []
    seen: set[str] = set()
    for posting in postings:
        key = role_key(posting)
        if posting.availability == _CLOSED or key in seen:
            continue
        discovered = as_discovered(posting)
        facts = preference_fit.facts(discovered)
        if not rules.shows(key, facts) or (is_old(posting) and key not in rules.liked):
            continue
        verdict = match_fit.fit(profile, discovered)
        if verdict.ok:
            seen.add(key)
            match = match_score.score_role(
                who,
                title=posting.title,
                skills=posting.skills,
                posted_at=posting.posted_at,
                adjustment=rules.adjust(key, facts),
                location=verdict.reason,
            )
            role = FittingRole(
                posting.title,
                posting.url,
                verdict.reason,
                key,
                match,
                tuple(posting.skills),
                posting.posted_at,
            )
            ranked.append((closeness(posting.title, profile.target_roles), role))
    ranked.sort(key=lambda item: (item[1].key not in rules.liked, -item[1].match.score, -item[0]))
    return [role for _, role in ranked]


def closest_role(profile: ProfileSnapshot, postings: list[RolePosting]) -> RolePosting | None:
    """When none fits, the open role of a kind the person targets (location
    aside) closest to their target titles: "Senior / Staff Fullstack
    Engineer" for a full-stack profile, never "Analytics Engineer" for
    sharing the word "engineer" (linear.app, 2026-11-05)."""
    kin = [p for p in of_targeted_kind(profile, postings) if not is_old(p)]
    targeted = set().union(*(match_fit.role_families(t) for t in profile.target_roles))
    return max(
        kin,
        key=lambda p: (
            bool(match_fit.role_families(p.title) & targeted),
            closeness(p.title, profile.target_roles),
        ),
        default=None,
    )


def of_targeted_kind(profile: ProfileSnapshot, postings: list[RolePosting]) -> list[RolePosting]:
    """Open roles of a kind the person targets, wherever they are."""
    return [
        p
        for p in postings
        if p.availability != _CLOSED and match_fit.role_fit(profile, as_discovered(p)).ok
    ]


def is_old(
    posting: RolePosting | SourcingDiscoveredPosting,
    now: datetime | None = None,
    *,
    max_age: timedelta = MAX_AGE,
) -> bool:
    """No date says nothing, so an undated posting is never old."""
    if posting.posted_at is None:
        return False
    return (now or datetime.now(UTC)) - posting.posted_at > max_age


def old_roles(postings: list[RolePosting]) -> int:
    """Open postings left out for their age."""
    return sum(1 for p in postings if p.availability != _CLOSED and is_old(p))


def role_key(posting: RolePosting) -> str:
    """Stable across re-research. Openings read off one careers page share
    its URL: the title and place tell them apart."""
    identity = "\n".join((posting.url or "", posting.title, posting.location or ""))
    return hashlib.sha256(identity.encode()).hexdigest()[:16]


def as_discovered(posting: RolePosting) -> SourcingDiscoveredPosting:
    workplace = posting.workplace_type or ("remote" if posting.remote else None)
    return SourcingDiscoveredPosting(
        title=posting.title,
        url=posting.url or "",
        locations=[posting.location] if posting.location else [],
        country=posting.country,
        workplace_type=workplace,
        employment_type=posting.employment_type,
        posted_at=posting.posted_at,
        skills=posting.skills,
        visa_sponsorship=posting.visa_sponsorship,
        relocation_support=posting.relocation_support,
    )
