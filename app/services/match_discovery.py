"""Job matching on the sourcing backend, in two stages.

Stage A (inroad-sourcing): public company discovery from a structured,
minimized request. Only target roles, a few generic skill terms, a city-level
location and a remote flag leave this service; never resume text, work
history, a summary or anything identifying.

Stage B (here): ranking the candidates against the user's own profile. That
stays personal and never goes to sourcing."""

from __future__ import annotations

import re
from typing import Any
from uuid import UUID

from app.core.settings import settings as api_settings
from app.pipelines.state import MatchCandidate, ProfileSnapshot
from app.schemas.sourcing import (
    SourcingDiscoveredCompany,
    SourcingDiscoveryRequest,
    SourcingDiscoveryRun,
)
from app.services.sourcing_client import SourcingClient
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


def discovery_request(
    profile: ProfileSnapshot, *, run_id: UUID, wanted: int
) -> SourcingDiscoveryRequest:
    city = (profile.location or "").split(",")[0]
    return SourcingDiscoveryRequest(
        request_id=f"match:{run_id}",
        roles=_generic(profile.target_roles, limit=4, max_chars=80),
        keywords=_generic(profile.skills, limit=6, max_chars=40),
        locations=_generic([city], limit=1, max_chars=60),
        remote=any("remote" in pref.lower() for pref in profile.work_preference),
        # Room for Stage B to choose from.
        # The user's saved companies are filtered out here, after discovery:
        # which companies someone is pursuing is theirs, not sourcing's.
        max_candidates=min(15, wanted * 2),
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


def rank(
    candidates: list[SourcingDiscoveredCompany], profile: ProfileSnapshot, *, wanted: int
) -> list[MatchCandidate]:
    """Deterministic and explainable: how well a listed role matches a
    target role, how many of the user's skills the listing mentions, and
    how sure discovery is of the company's domain."""
    skills = [s.lower() for s in profile.skills if s]
    scored: list[tuple[float, MatchCandidate]] = []
    for candidate in candidates:
        role_score, title = _role_score(candidate.role_titles, profile.target_roles)
        text = " ".join(
            filter(None, [*candidate.role_titles, *(e.snippet for e in candidate.evidence)])
        ).lower()
        skill_hits = sum(1 for skill in skills if skill in text)
        score = (
            3 * role_score
            + min(skill_hits, 3)
            + (1 if candidate.confidence == "high" else 0)
            + (0.5 if candidate.source == "ats_board" else 0)
        )
        scored.append(
            (
                score,
                MatchCandidate(
                    domain=candidate.domain,
                    matched_role_title=title or next(iter(candidate.role_titles), None),
                    matched_role_url=candidate.evidence[0].url if candidate.evidence else None,
                ),
            )
        )
    scored.sort(key=lambda item: (-item[0], item[1].domain))
    return [candidate for _, candidate in scored[:wanted]]
