"""What sourcing's opportunity index answers, turned into discovery
candidates, as pure rules. Each company becomes the same shape discovery
returns, so the fit check (match_discovery.rank) judges it the same way:
nothing is shown because the index had it, only because it fits.

- An open role read from the company's own board is a posting, like any
  discovery posting.
- A hiring post with no open role is offered as its own posting: the post's
  words, places and date, so the fit check reads where and what it is for.
- Funding alone is never a match here; it rides along as a note.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.schemas.sourcing import (
    SourcingDiscoveredCompany,
    SourcingDiscoveredPosting,
    SourcingDiscoveryEvidence,
    SourcingDiscoveryRequest,
    SourcingOpportunity,
    SourcingOpportunityEvidence,
    SourcingOpportunityRequest,
)

OPEN_ROLE = "open_role"
HIRING_POST = "hiring_post"
FUNDING = "funding"
# match_source on a saved match: where the evidence came from.
SOURCE_OPEN_ROLE = "index_open_role"
SOURCE_HIRING_POST = "hiring_post"
MAX_ALTERNATIVES = 4

_PROVIDERS = {
    "signal:hn_hiring": "Hacker News",
    "signal:bluesky": "Bluesky",
    "signal:first_party": "the company's own site",
}


def request_from(discovery: SourcingDiscoveryRequest, *, limit: int) -> SourcingOpportunityRequest:
    """The discovery request's own minimized fields, nothing more."""
    return SourcingOpportunityRequest(
        roles=discovery.roles,
        keywords=discovery.keywords,
        locations=discovery.locations,
        remote=discovery.remote,
        onsite=discovery.onsite,
        relocation=discovery.relocation,
        relocation_places=discovery.relocation_places,
        limit=limit,
    )


def _posting(e: SourcingOpportunityEvidence) -> SourcingDiscoveredPosting | None:
    if not e.url:
        return None
    return SourcingDiscoveredPosting(
        title=e.title,
        url=e.url,
        locations=e.locations,
        country=e.countries[0] if e.countries else None,
        workplace_type=e.workplace_type,
        posted_at=e.event_at,
        description=e.excerpt,
    )


def _where(e: SourcingOpportunityEvidence) -> str:
    return _PROVIDERS.get(e.source, "a public source")


def note(e: SourcingOpportunityEvidence) -> str:
    """One plain line a person reads beside the match."""
    day = (e.event_at or e.observed_at).date().isoformat()
    if e.evidence_type == OPEN_ROLE:
        return f"Open role on their own job board, seen {e.observed_at.date().isoformat()}"
    if e.evidence_type == HIRING_POST:
        return f"Hiring post on {_where(e)}, {day}"
    return f"Funding news, {day}"


@dataclass(frozen=True)
class Converted:
    companies: list[SourcingDiscoveredCompany]
    # Lines to show beside each domain's match: the evidence behind it.
    notes: dict[str, list[str]]


def to_candidates(items: list[SourcingOpportunity]) -> Converted:
    companies: list[SourcingDiscoveredCompany] = []
    notes: dict[str, list[str]] = {}
    for item in items:
        roles = [e for e in item.evidence if e.evidence_type == OPEN_ROLE]
        posts = [e for e in item.evidence if e.evidence_type == HIRING_POST]
        lead = roles or posts
        postings = [p for e in lead if (p := _posting(e))]
        if not postings:
            continue
        origin = SOURCE_OPEN_ROLE if roles else SOURCE_HIRING_POST
        companies.append(
            SourcingDiscoveredCompany(
                domain=item.domain,
                company_name=item.company_name,
                source="index",
                resolution="known_board" if roles else "hiring_post",
                confidence="high" if roles else "medium",
                proof_url=postings[0].url,
                verified_via="ats_proof" if roles else "hiring_post",
                origin=origin,
                role_titles=[p.title for p in postings],
                posting=postings[0],
                alternatives=postings[1 : 1 + MAX_ALTERNATIVES],
                evidence=[
                    SourcingDiscoveryEvidence(url=e.url, title=e.title, snippet=e.excerpt)
                    for e in posts
                    if e.url
                ],
            )
        )
        seen: dict[str, None] = {}
        for e in (
            *roles[:1],
            *posts[:1],
            *(e for e in item.evidence if e.evidence_type == FUNDING),
        ):
            seen.setdefault(note(e), None)
        notes[item.domain] = list(seen)
    return Converted(companies, notes)
