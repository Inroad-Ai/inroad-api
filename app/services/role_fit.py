"""Which of a researched company's open jobs fit the person, by the same
rules matching uses (match_fit): location by work preference, seniority,
role family and stack. Computed on read, so a profile change shows at once."""

from __future__ import annotations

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


def fitting_roles(profile: ProfileSnapshot, postings: list[RolePosting]) -> list[FittingRole]:
    fitting: list[FittingRole] = []
    seen: set[str] = set()
    for posting in postings:
        if posting.availability == _CLOSED or posting.url in seen:
            continue
        verdict = match_fit.fit(profile, _as_discovered(posting))
        if verdict.ok:
            seen.add(posting.url or posting.title)
            fitting.append(FittingRole(posting.title, posting.url, verdict.reason))
    return fitting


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
    )
