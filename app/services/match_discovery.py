"""Job matching on the sourcing backend, in two stages.

Stage A (inroad-sourcing): public company discovery from a structured,
minimized request. Only target roles, a few generic skill terms, a city-level
location and a remote flag leave this service; never resume text, work
history, a summary or anything identifying.

Stage B (here): ranking the candidates against the user's own profile. That
stays personal and never goes to sourcing."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from app.core.settings import settings as api_settings
from app.pipelines.state import MatchCandidate, ProfileSnapshot
from app.schemas.sourcing import (
    SourcingDiscoveredCompany,
    SourcingDiscoveryRequest,
    SourcingDiscoveryRun,
)
from app.services import match_fit
from app.services.skill_selection import skills_for_roles
from app.services.sourcing_client import SourcingClient
from app.utils.countries import country_code, country_name
from app.utils.timing import elapsed_ms

_GENERIC = re.compile(r"^[\w .,'/&()+#-]+$")
_IDENTIFYING = re.compile(
    r"@|https?://|www\.|\d{6,}|\+\d{2,}|(?:\d[\s().-]*){7,}"  # emails, URLs, phone numbers
    r"|[\w-]\.[a-z]{2,}/|\b(?:linkedin|github|gitlab|twitter|x)\.com\b",  # profile links
    re.IGNORECASE,
)


class DiscoveryFailed(Exception):
    """Carries sourcing's error code at most."""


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


# How a relocation search names each onboarding region; "worldwide" adds none.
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


def discovery_request(
    profile: ProfileSnapshot, *, run_id: UUID, wanted: int
) -> SourcingDiscoveryRequest:
    city = (profile.location or "").split(",")[0].strip()
    code = country_code(profile.location or "")
    country = country_name(code) if code else None
    preferences = {pref.lower() for pref in profile.work_preference}
    roles = _generic(profile.target_roles, limit=4, max_chars=80)
    role_skills = [
        _generic(skills, limit=2, max_chars=40) for skills in skills_for_roles(profile, roles)
    ]
    return SourcingDiscoveryRequest(
        request_id=f"match:{run_id}",
        roles=roles,
        keywords=_generic(
            [s for skills in role_skills for s in skills] + profile.skills, limit=6, max_chars=40
        ),
        role_skills=role_skills,
        locations=_generic([city, country or ""], limit=2, max_chars=60),
        remote="remote" in preferences,
        onsite=bool(preferences & {"onsite", "hybrid"}),
        relocation="relocation" in preferences,
        relocation_places=[
            _REGION_SEARCH_NAMES[r] for r in profile.regions if r in _REGION_SEARCH_NAMES
        ][:4],
        # Room for Stage B's fit check, which rejects most of what the open
        # web offers (2026-10-31 baseline). The user's saved companies are
        # filtered out here, after discovery: which companies someone is
        # pursuing is theirs, not sourcing's.
        max_candidates=min(15, wanted * 3),
    )


async def discover(
    client: SourcingClient, request: SourcingDiscoveryRequest
) -> SourcingDiscoveryRun:
    run = await client.submit_discovery(request)
    if not run.is_terminal:
        run = await client.wait_for_discovery(
            run.id, timeout=api_settings.sourcing_discovery_timeout_seconds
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


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9+#]+", text.lower()) if len(w) > 1}


def _role_score(titles: list[str], roles: list[str]) -> tuple[float, str | None]:
    best, best_title = 0.0, None
    for title in titles:
        title_words = _words(title)
        for role in roles:
            role_words = _words(role)
            if role_words:
                score = len(title_words & role_words) / len(role_words)
                if score > best:
                    best, best_title = score, title
    return best, best_title


@dataclass(frozen=True)
class Ranked:
    candidates: list[MatchCandidate]
    # Why the rest were dropped, by reason: kept in the step output.
    rejected: dict[str, int]


def rank(
    candidates: list[SourcingDiscoveredCompany], profile: ProfileSnapshot, *, wanted: int
) -> Ranked:
    """Only postings that fit the person (match_fit) are kept, never padded.
    Among them, deterministic and explainable: how well the posting's title
    matches a target role, how many of the person's skills it names, and how
    recently it was posted."""
    skills = [s.lower() for s in profile.skills if s]
    rejected: dict[str, int] = {}
    scored: list[tuple[float, MatchCandidate]] = []
    for candidate in candidates:
        if candidate.posting is None:
            rejected["no_posting"] = rejected.get("no_posting", 0) + 1
            continue
        # The searched posting first, then the board's other postings for the
        # same roles: the first that fits is the match.
        options = [candidate.posting, *candidate.alternatives]
        verdicts = [
            (option, match_fit.fit(profile, option, candidate.company_evidence))
            for option in options
        ]
        posting, verdict = next(((o, v) for o, v in verdicts if v.ok), verdicts[0])
        if not verdict.ok:
            # "location ... does not fit ..." varies by posting: count it once.
            key = "location" if verdict.reason.startswith("location") else verdict.reason
            rejected[key] = rejected.get(key, 0) + 1
            continue
        role_score, _ = _role_score([posting.title], profile.target_roles)
        text = " ".join(
            filter(None, [posting.title, *(e.snippet for e in candidate.evidence)])
        ).lower()
        skill_hits = sum(1 for skill in skills if skill in text)
        score = 3 * role_score + min(skill_hits, 3) + _recency(posting.posted_at)
        scored.append(
            (
                score,
                MatchCandidate(
                    domain=candidate.domain,
                    matched_role_title=posting.title,
                    matched_role_url=posting.url,
                    matched_posted_text=(
                        posting.posted_at.date().isoformat() if posting.posted_at else None
                    ),
                    fit_reason=verdict.reason,
                ),
            )
        )
    scored.sort(key=lambda item: (-item[0], item[1].domain))
    return Ranked([candidate for _, candidate in scored[:wanted]], rejected)


def _recency(posted_at: datetime | None) -> float:
    if posted_at is None:
        return 0.0
    age_days = (datetime.now(UTC) - posted_at).days
    return 1.0 if age_days <= 30 else 0.5 if age_days <= 90 else 0.0
