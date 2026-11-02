"""Which of a researched company's open jobs fit the person, by the same
rules matching uses (match_fit): location by work preference, seniority,
role family and stack. Computed on read, so a profile change shows at once."""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.pipelines.state import ProfileSnapshot
from app.schemas.dossier import RolePosting
from app.schemas.sourcing import SourcingDiscoveredPosting
from app.services import match_fit

_CLOSED = "not_seen_in_latest_scan"


@dataclass(frozen=True)
class FittingRole:
    title: str
    url: str | None
    reason: str
    # What the posting names, for the Overview's skills-in-demand chart.
    skills: tuple[str, ...] = ()


def fitting_roles(profile: ProfileSnapshot, postings: list[RolePosting]) -> list[FittingRole]:
    """Closest to the person first: how much of a target role the title
    says, then how many of their skills the posting names."""
    own = {skill.lower() for skill in profile.skills}
    ranked: list[tuple[float, int, FittingRole]] = []
    seen: set[tuple[str, str, str]] = set()
    for posting in postings:
        key = _key(posting)
        if posting.availability == _CLOSED or key in seen:
            continue
        verdict = match_fit.fit(profile, _as_discovered(posting))
        if verdict.ok:
            seen.add(key)
            skills = sum(1 for skill in posting.skills if skill.lower() in own)
            ranked.append(
                (
                    closeness(posting.title, profile.target_roles),
                    skills,
                    FittingRole(posting.title, posting.url, verdict.reason, tuple(posting.skills)),
                )
            )
    ranked.sort(key=lambda item: (-item[0], -item[1]))
    return [role for _, _, role in ranked]


def _key(posting: RolePosting) -> tuple[str, str, str]:
    """Openings read off one careers page share its URL: the title and place
    tell them apart."""
    return (posting.url or "", posting.title, posting.location or "")


def closeness(title: str, targets: list[str]) -> float:
    """Share of a target role's words the title has, best target counting."""
    words = _words(title)
    return max(
        (len(words & _words(t)) / len(_words(t)) for t in targets if _words(t)),
        default=0.0,
    )


def _words(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9+#]+", text.lower()))


def _as_discovered(posting: RolePosting) -> SourcingDiscoveredPosting:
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
    )
