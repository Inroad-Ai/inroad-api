"""Job matching on the sourcing backend, in two stages.

Stage A (inroad-sourcing): public company discovery from a structured,
minimized request. Only target roles, a few generic skill terms, a city-level
location and a remote flag leave this service; never resume text, work
history, a summary or anything identifying.

Stage B (here): ranking the candidates against the user's own profile. That
stays personal and never goes to sourcing."""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from uuid import UUID

from app.core.errors import AppError
from app.core.settings import settings as api_settings
from app.pipelines.state import MatchCandidate, ProfileSnapshot
from app.schemas.sourcing import (
    SourcingDiscoveredCompany,
    SourcingDiscoveredPosting,
    SourcingDiscoveryRequest,
    SourcingDiscoveryRun,
)
from app.services import match_facts, match_fit, match_score, preference_fit, role_fit
from app.services.match_widen import OLD_REASON
from app.services.preference_fit import Learned
from app.services.skill_selection import skills_for_roles
from app.services.sourcing_client import SourcingClient
from app.utils.countries import country_code, country_name
from app.utils.places import city_of
from app.utils.timing import elapsed_ms

_GENERIC = re.compile(r"^[\w .,'/&()+#-]+$")
_IDENTIFYING = re.compile(
    r"@|https?://|www\.|\d{6,}|\+\d{2,}|(?:\d[\s().-]*){7,}"  # emails, URLs, phone numbers
    r"|[\w-]\.[a-z]{2,}/|\b(?:linkedin|github|gitlab|twitter|x)\.com\b",  # profile links
    re.IGNORECASE,
)


_DISCOVERY_FAILURE_MESSAGES = {
    "collection_disabled": "Company search is not switched on yet. Try again once it is.",
    "provider_unavailable": "The company search provider is down right now. Try again later.",
    "deadline_exceeded": "The company search took too long. Try again.",
    "dispatch_failed": "The company search could not be started. Try again in a moment.",
    "dispatch_lost": "The company search never started. Try again in a moment.",
    "abandoned": "The company search was interrupted. Try again.",
}
_DISCOVERY_FAILURE_DEFAULT = "The company search failed. Try again in a moment."


# How many companies one request asks for, and the most a deeper one may.
_ASKED = 15
_ASKED_MOST = 60


class DiscoveryFailed(AppError):
    """A 4xx so the run records a message the user can read; the code is
    sourcing's own."""

    def __init__(self, code: str) -> None:
        super().__init__(
            code,
            _DISCOVERY_FAILURE_MESSAGES.get(code, _DISCOVERY_FAILURE_DEFAULT),
            status_code=424,
        )


def _generic(values: list[str], *, limit: int, max_chars: int) -> list[str]:
    kept: list[str] = []
    for value in values:
        text = " ".join(str(value).split())
        if (
            text
            and len(text) <= max_chars
            and _GENERIC.match(text)
            and not _IDENTIFYING.search(text)
            and text.lower() not in (k.lower() for k in kept)
        ):
            kept.append(text)
        if len(kept) == limit:
            break
    return kept


# How a relocation search names each onboarding region.
_REGION_SEARCH_NAMES = {
    "pakistan": "Pakistan",
    "middle_east": "Middle East",
    "gulf_saudi": "Saudi Arabia",
    "uae": "UAE",
    "europe": "Europe",
    "uk": "UK",
    "us": "United States",
    "canada": "Canada",
}


def relocation_places(regions: list[str]) -> list[str]:
    """Every chosen region, named for the search; they share one search, so
    more places cost nothing extra. "Anywhere" means all of them: no place
    narrows the search, even if others were saved beside it."""
    if "worldwide" in regions:
        return []
    return [_REGION_SEARCH_NAMES[r] for r in regions if r in _REGION_SEARCH_NAMES]


def discovery_request(
    profile: ProfileSnapshot,
    *,
    run_id: UUID,
    wanted: int,
    search_roles: list[str] | None = None,
    pass_name: str = "",
    saved_count: int = 0,
) -> SourcingDiscoveryRequest:
    """`search_roles` replaces the profile's roles in the request only; the
    fit checks keep reading the profile's own. `saved_count` makes the
    request deeper: the best 15 are the same every day, so someone who saved them
    would never be shown a sixteenth."""
    city = city_of(profile.location) or ""
    code = country_code(profile.location or "")
    country = country_name(code) if code else None
    preferences = {pref.lower() for pref in profile.work_preference}
    roles = _generic(
        profile.target_roles if search_roles is None else search_roles, limit=4, max_chars=80
    )
    role_skills = [
        _generic(skills, limit=2, max_chars=40) for skills in skills_for_roles(profile, roles)
    ]
    return SourcingDiscoveryRequest(
        request_id=f"match:{run_id}{pass_name}",
        roles=roles,
        keywords=_generic(
            [s for skills in role_skills for s in skills] + profile.skills, limit=6, max_chars=40
        ),
        role_skills=role_skills,
        locations=_generic([city, country or ""], limit=2, max_chars=60),
        remote="remote" in preferences,
        onsite=bool(preferences & {"onsite", "hybrid"}),
        relocation="relocation" in preferences,
        relocation_places=relocation_places(profile.regions),
        # Room for Stage B's fit check, which rejects most of what the open
        # web offers (2026-10-31 baseline). The user's saved companies are
        # filtered out here, after discovery: which companies someone is
        # pursuing is theirs, not sourcing's. Only a depth in steps of 15 leaves.
        max_candidates=_depth(min(_ASKED, wanted * 3), saved_count),
    )


def _depth(asked: int, saved_count: int) -> int:
    steps = -(-saved_count // _ASKED)
    return min(_ASKED_MOST, asked + steps * _ASKED)


async def discover(
    client: SourcingClient,
    request: SourcingDiscoveryRequest,
    on_read: Callable[[SourcingDiscoveryRun], Awaitable[None]] | None = None,
) -> SourcingDiscoveryRun:
    run = await client.submit_discovery(request)
    if not run.is_terminal:
        run = await client.wait_for_discovery(
            run.id, timeout=api_settings.sourcing_discovery_timeout_seconds, on_read=on_read
        )
    if run.status.value == "failed":
        raise DiscoveryFailed(run.error.code if run.error else "unknown")
    return run


def sourcing_timings(run: SourcingDiscoveryRun) -> list[dict[str, Any]]:
    """Sourcing's own stages, prefixed, after the time its job sat queued."""
    queued = (
        [{"stage": "sourcing.queue", "ms": elapsed_ms(run.created_at, run.started_at)}]
        if run.created_at and run.started_at
        else []
    )
    return queued + [{**t, "stage": f"sourcing.{t.get('stage')}"} for t in run.timings]


MAX_SPARES = 3


@dataclass(frozen=True)
class Ranked:
    candidates: list[MatchCandidate]
    # Fit the person as well as `candidates` do, ranked after them.
    spares: list[MatchCandidate]
    # Why the rest were dropped, by reason: kept in the step output.
    rejected: dict[str, int]


def merge_ranked(first: Ranked, second: Ranked, *, wanted: int) -> Ranked:
    """The first search's matches come first: the second only runs when the
    first found too few, so there is nothing better to interleave."""
    seen: set[str] = set()
    ordered = []
    for candidate in [*first.candidates, *first.spares, *second.candidates, *second.spares]:
        if candidate.domain not in seen:
            seen.add(candidate.domain)
            ordered.append(candidate)
    rejected = dict(first.rejected)
    for reason, count in second.rejected.items():
        rejected[reason] = rejected.get(reason, 0) + count
    return Ranked(ordered[:wanted], ordered[wanted : wanted + MAX_SPARES], rejected)


# A staffing or recruiting firm posts other companies' jobs, so it is not a
# place to work. Read off the company's own name and domain only.
_AGENCY = re.compile(
    r"staffing|recruit|headhunt|manpower|talent[-_ ]?(?:solutions|partners|acquisition|source)|"
    r"placement|executive[-_ ]?search",
    re.IGNORECASE,
)


def is_agency(candidate: SourcingDiscoveredCompany) -> bool:
    return bool(_AGENCY.search(f"{candidate.company_name or ''} {candidate.domain}"))


def rank(
    candidates: list[SourcingDiscoveredCompany],
    profile: ProfileSnapshot,
    *,
    wanted: int,
    learned: Learned | None = None,
    max_age: timedelta = role_fit.MAX_AGE,
) -> Ranked:
    """Only postings that fit the person (match_fit) and that their ratings
    do not rule out are kept, never padded. Among them, deterministic and
    explainable: the match score (match_score), which reads the role, the
    person's skills, level, recency and their ratings."""
    learned = learned or Learned()
    who = match_score.person(profile)
    rejected: dict[str, int] = {}
    scored: list[tuple[bool, float, MatchCandidate]] = []
    for candidate in candidates:
        if is_agency(candidate):
            rejected["staffing agency"] = rejected.get("staffing agency", 0) + 1
            continue
        if candidate.posting is None:
            lead = _unverified_lead(candidate)
            if lead is None:
                rejected["no_posting"] = rejected.get("no_posting", 0) + 1
            else:
                scored.append((True, REGISTER_LEAD_SCORE, lead))
            continue
        # The searched posting and the board's other postings for the same
        # roles: of those that fit, the best scoring is the match.
        options = [candidate.posting, *candidate.alternatives]
        verdicts = [
            (
                option,
                _taught_fit(learned, option)
                or match_fit.fit(profile, option, candidate.company_evidence),
            )
            for option in options
        ]

        def full_score(option, _candidate=candidate) -> match_score.MatchScore:
            text = " ".join(
                filter(
                    None,
                    [option.title, option.description, *(e.snippet for e in _candidate.evidence)],
                )
            )
            return match_score.score_role(
                who,
                title=option.title,
                skills=option.skills,
                posted_at=option.posted_at,
                text=text,
                adjustment=learned.adjust(preference_fit.facts(option)),
            )

        def score_of(option) -> int:
            return full_score(option).score

        fresh_fits = [
            (o, v) for o, v in verdicts if v.ok and not role_fit.is_old(o, max_age=max_age)
        ]
        if fresh_fits:
            posting, verdict = max(fresh_fits, key=lambda item: score_of(item[0]))
        else:
            posting, verdict = next(((o, v) for o, v in verdicts if v.ok), verdicts[0])
            if verdict.ok:
                verdict = match_fit.Fit(False, OLD_REASON)
        if not verdict.ok:
            # "location ... does not fit ..." varies by posting: count it once.
            key = "location" if verdict.reason.startswith("location") else verdict.reason
            rejected[key] = rejected.get(key, 0) + 1
            continue
        result = full_score(posting)
        score = result.score
        if score < match_score.MIN_MATCH_SCORE:
            rejected["weak fit"] = rejected.get("weak fit", 0) + 1
            continue
        seen = match_facts.facts(posting, result, profile)
        scored.append(
            (
                seen.other_city,
                score,
                MatchCandidate(
                    domain=candidate.domain,
                    company_name=candidate.company_name,
                    matched_role_title=posting.title,
                    matched_role_url=posting.url,
                    matched_posted_text=(
                        posting.posted_at.date().isoformat() if posting.posted_at else None
                    ),
                    fit_reason=verdict.reason,
                    fit_score=score,
                    # Another city is what to know about the job, not why it fits.
                    fit_reasons=fit_reasons(result, "" if seen.other_city else verdict.reason),
                    verified_via=candidate.verified_via or "ats_proof",
                    match_source=_match_source(candidate),
                    facts=seen,
                ),
            )
        )
    # A job in another city comes after every job they could take from home.
    scored.sort(key=lambda item: (item[0], -item[1], item[2].domain))
    ordered = [candidate for *_, candidate in scored]
    return Ranked(ordered[:wanted], ordered[wanted : wanted + MAX_SPARES], rejected)


# A company whose site was checked but with no open role shown: always below a scored role.
REGISTER_LEAD_SCORE = 20


def _match_source(candidate: SourcingDiscoveredCompany) -> str:
    if candidate.origin:
        return candidate.origin
    return "index" if candidate.source == "index" else "ats_search"


def _unverified_lead(candidate: SourcingDiscoveredCompany) -> MatchCandidate | None:
    """A register lead sourcing checked by domain only: kept, scored low."""
    if candidate.verified_via != "domain_check":
        return None
    return MatchCandidate(
        domain=candidate.domain,
        company_name=candidate.company_name,
        fit_score=REGISTER_LEAD_SCORE,
        fit_reasons=["Company site checked", "No open role verified yet"],
        verified_via="domain_check",
        match_source=candidate.origin or "register",
    )


def fit_reasons(result: match_score.MatchScore, where: str) -> list[str]:
    """Short, plain lines for the list: the parts that count in the person's favour."""
    reasons: list[str] = []
    for part in result.parts:
        if part.value is None or part.value < 0.5:
            continue
        # A level next to theirs is what to know about the job, not why it fits (JobFacts.gap).
        if part.name == "Level" and part.value < 1:
            continue
        if part.name in ("Role", "Skills", "Level", "Posted"):
            reasons.append(part.detail)
    if where:
        reasons.append(where)
    return reasons[:4]


def _taught_fit(learned: Learned, posting: SourcingDiscoveredPosting) -> match_fit.Fit | None:
    if learned.rules_out(preference_fit.facts(posting)):
        return match_fit.Fit(False, "ruled out by your ratings")
    return None
