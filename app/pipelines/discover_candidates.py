"""Node: runs the search queries build_search_queries produced, extracts
distinct company/role postings from the raw hits, resolves each company
name to an actual domain, and drops anything the user already has saved.

The part most likely to need tuning once real match runs are seen - see
inroad-docs docs/architecture/services/api.md."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from typing import Any

from app.core.config import settings
from app.core.settings import settings as api_settings
from app.pipelines.job_seeker.services import evidence as job_seeker_evidence
from app.pipelines.job_seeker.services.live_matches import LiveMatches
from app.pipelines.state import CompanyMatchState, MatchCandidate
from app.pipelines.step_logging import logged_step
from app.schemas.match import ExtractedPosting, ExtractedPostings
from app.schemas.sourcing import (
    SourcingDiscoveredCompany,
    SourcingDiscoveryRequest,
    SourcingDiscoveryRun,
)
from app.services import (
    match_discovery,
    match_ratings,
    match_suggestions,
    match_widen,
    role_widening,
    run_stop,
)
from app.services import matching as matching_service
from app.services.coach import registry as coach
from app.services.match_notes import DISCOVERY_FAILED_WARNING, WIDER_SEARCH_FAILED_WARNING
from app.services.olostep_client import OlostepError, SearchHit, search
from app.services.sourcing_client import SourcingClient
from app.utils.domain import is_valid_domain, normalize_domain
from app.utils.timing import StageTimings

logger = logging.getLogger(__name__)


# Search results on these are never the company's own site - skip them both
# when resolving "{company_name} official website" and when deciding
# whether a posting's own source_url already points at the company's site.
# Includes job boards/social platforms and white-labeled ATS platforms
# (Workable, Greenhouse, Lever, etc.) - a posting hosted at
# apply.workable.com/{company}/... is not the company's own domain even
# though it's not a generic job board either.
_NON_COMPANY_HOSTS = (
    "indeed.com",
    "linkedin.com",
    "glassdoor.com",
    "ziprecruiter.com",
    "monster.com",
    "wellfound.com",
    "workatastartup.com",
    "facebook.com",
    "twitter.com",
    "x.com",
    "instagram.com",
    "google.com",
    "crunchbase.com",
    "wikipedia.org",
    "workable.com",
    "works-hub.com",
    "greenhouse.io",
    "lever.co",
    "bamboohr.com",
    "breezy.hr",
    "smartrecruiters.com",
    "jobvite.com",
    "ashbyhq.com",
    "myworkdayjobs.com",
    "icims.com",
    "taleo.net",
    "recruitee.com",
    "teamtailor.com",
    "personio.de",
    "personio.com",
    "bebee.com",
)

_EXTRACT_PROMPT = (
    "The candidate is looking for one of these roles: {target_roles} "
    "(skills: {skills}; work preference: {work_preference}; location: "
    "{location}).\n\n"
    "Extract distinct job postings from the search results below that "
    "plausibly match this candidate's roles, seniority, and stated "
    "preferences. For each one, give the hiring company's name, the role "
    "title if stated, how recent the posting appears (copy the result's "
    'own phrasing, e.g. "2 days ago," omit if no date is given), and the '
    "source URL.\n\n"
    "Rules:\n"
    "- One entry per distinct company. If the same company appears in "
    "multiple results, keep the most specific or recent one.\n"
    "- Skip a result that isn't a real, identifiable company: aggregator "
    "pages, generic listings with no named employer.\n"
    "- Skip anything that clearly doesn't match the stated roles or "
    "seniority, even if it superficially mentions a similar title.\n\n"
    "Search results:\n{hits}"
)


async def _search_one(query: str) -> list[SearchHit]:
    try:
        return await search(query)
    except OlostepError:
        return []


async def _collect_hits(queries: list[str]) -> list[SearchHit]:
    results = await asyncio.gather(*(_search_one(query) for query in queries))
    hits = [hit for batch in results for hit in batch]
    return hits[: settings.match_max_search_hits]


def _format_hits(hits: list[SearchHit]) -> str:
    lines = []
    for hit in hits:
        parts = [hit.title or hit.url]
        if hit.description:
            parts.append(hit.description)
        parts.append(hit.url)
        lines.append(" - ".join(parts))
    return "\n".join(lines)


def _is_company_site(url: str) -> bool:
    host = url.split("//", 1)[-1].split("/", 1)[0].lower()
    return not any(blocked in host for blocked in _NON_COMPANY_HOSTS)


async def _resolve_domain(posting: ExtractedPosting) -> str | None:
    """The posting's own source URL, if it's already on the company's own
    site, beats a name search - a short, common company name can collide
    with an unrelated company of the same name (seen in practice: "Turing"
    resolved to a Japanese self-driving startup instead of the actual
    poster, a remote-hiring platform, when the posting's own URL - already
    on the right domain - was ignored in favor of a name search)."""
    if posting.source_url and _is_company_site(posting.source_url):
        domain = normalize_domain(posting.source_url)
        if is_valid_domain(domain):
            return domain

    try:
        hits = await search(f'"{posting.company_name}" official website')
    except OlostepError:
        return None
    for hit in hits:
        if not _is_company_site(hit.url):
            continue
        domain = normalize_domain(hit.url)
        if is_valid_domain(domain):
            return domain
    return None


# The index cannot skip saved companies, so it is asked for that many more. Its own limit.
MAX_INDEX_ROWS = 100


@dataclass(frozen=True)
class _Pass:
    ranked: match_discovery.Ranked
    # Prefixed by where each was left out: "sourcing.<why>" and "fit.<why>".
    rejected: dict[str, int]
    warnings: list[str]
    timings: list[dict[str, Any]]
    domains: set[str]


def _add(totals: dict[str, int], more: dict[str, int]) -> dict[str, int]:
    return {key: totals.get(key, 0) + more.get(key, 0) for key in [*totals, *more]}


async def _no_index() -> tuple[job_seeker_evidence.Converted, list[str]]:
    return job_seeker_evidence.EMPTY, []


async def _discover_with_index(
    client: SourcingClient,
    request: SourcingDiscoveryRequest,
    index: Awaitable[tuple[job_seeker_evidence.Converted, list[str]]],
    on_read: Callable[[SourcingDiscoveryRun], Awaitable[None]],
) -> tuple[SourcingDiscoveryRun | None, job_seeker_evidence.Converted, list[str]]:
    """Discovery and the index side by side. When discovery fails but the
    index found companies, those are still offered (with a warning) rather
    than failing the run; with nothing from either, discovery's error stands."""
    discovered, from_index = await asyncio.gather(
        match_discovery.discover(client, request, on_read), index, return_exceptions=True
    )
    if isinstance(from_index, BaseException):
        # index_candidates catches every Exception; anything left is a
        # cancellation and must propagate.
        raise from_index
    indexed, warnings = from_index
    if isinstance(discovered, BaseException):
        if isinstance(discovered, run_stop.SearchStopped):
            raise discovered
        if not isinstance(discovered, Exception) or not indexed.companies:
            raise discovered
        logger.warning("discovery failed, using the index only: %s", type(discovered).__name__)
        return None, indexed, [*warnings, DISCOVERY_FAILED_WARNING]
    return discovered, indexed, warnings


def _merge_index(
    discovered: list[SourcingDiscoveredCompany], indexed: list[SourcingDiscoveredCompany]
) -> list[SourcingDiscoveredCompany]:
    """A company both found keeps discovery's record, with the index's postings
    added as alternatives: rank() tries each, so a fitting index posting is not
    lost behind discovery's own (say, a hybrid role when the remote one fits)."""
    by_domain = {c.domain: c for c in indexed}
    merged: list[SourcingDiscoveredCompany] = []
    for company in discovered:
        extra = by_domain.pop(company.domain, None)
        if extra is not None and company.posting is None:
            company = extra  # a proven open role beats an unverified lead
        elif extra is not None and extra.posting is not None and company.posting is not None:
            have = {p.url for p in [company.posting, *company.alternatives]}
            more = [p for p in [extra.posting, *extra.alternatives] if p.url not in have]
            company = company.model_copy(update={"alternatives": [*company.alternatives, *more]})
        merged.append(company)
    return merged + list(by_domain.values())


def _with_evidence(
    ranked: match_discovery.Ranked, notes: dict[str, list[str]]
) -> match_discovery.Ranked:
    """The evidence line goes first among a match's reasons: it is the proof."""
    if not notes:
        return ranked

    def noted(c: MatchCandidate) -> MatchCandidate:
        lines = notes.get(c.domain)
        if not lines:
            return c
        return c.model_copy(update={"fit_reasons": [*lines[:2], *c.fit_reasons][:4]})

    return match_discovery.Ranked(
        [noted(c) for c in ranked.candidates], [noted(c) for c in ranked.spares], ranked.rejected
    )


async def _discover_pass(
    state: CompanyMatchState,
    client: SourcingClient,
    *,
    wanted: int,
    saved: set[str],
    skip: set[str],
    live: LiveMatches,
    search_roles: list[str] | None = None,
    pass_name: str = "",
) -> _Pass | None:
    request = match_discovery.discovery_request(
        state.profile,
        run_id=state.pipeline_run_id,
        wanted=wanted,
        search_roles=search_roles,
        pass_name=pass_name,
        saved_count=len(skip),
    )
    if not request.roles:
        return None
    taught = await match_ratings.taught(state.db, user_id=state.user_id, goal_id=state.goal_id)
    timings = StageTimings()
    with timings.stage(f"sourcing_discovery{pass_name}"):
        # The first pass also reads the job seeker's opportunity index, at the
        # same time; it is off unless INROAD_JOB_SEEKER_EVIDENCE_ENABLED.
        index = (
            job_seeker_evidence.index_candidates(
                client, request, limit=min(MAX_INDEX_ROWS, wanted * 3 + len(saved))
            )
            if not pass_name
            else _no_index()
        )
        outcome, indexed, index_warnings = await _discover_with_index(
            client, request, index, live.reader(skip=skip, learned=taught.learned)
        )
    found = _merge_index(outcome.candidates if outcome else [], indexed.companies)
    fresh = [c for c in found if c.domain not in skip]
    ranked = match_discovery.rank(
        fresh,
        state.profile,
        wanted=wanted,
        learned=taught.learned,
        max_age=match_widen.max_age(state.widen),
    )
    ranked = _with_evidence(ranked, indexed.notes)
    # Only the person's own companies: the wider pass also skips what the first one saw.
    already_saved = sum(1 for c in found if c.domain in saved)
    return _Pass(
        ranked=ranked,
        rejected={f"sourcing.{k}": v for k, v in (outcome.rejected if outcome else {}).items()}
        | {f"fit.{k}": v for k, v in ranked.rejected.items()}
        | ({"already_saved": already_saved} if already_saved else {}),
        warnings=[*(outcome.warnings if outcome else []), *index_warnings],
        timings=timings.stages + (match_discovery.sourcing_timings(outcome) if outcome else []),
        domains={c.domain for c in found},
    )


async def _discover_via_sourcing(state: CompanyMatchState) -> dict[str, Any]:
    existing = await matching_service.list_existing_company_domains(
        state.db, user_id=state.user_id, goal_id=state.goal_id
    )
    wanted = settings.match_default_company_count
    client = SourcingClient.from_settings()
    live = LiveMatches(state, wanted=wanted)
    try:
        first = await _discover_pass(
            state, client, wanted=wanted, saved=existing, skip=existing, live=live
        )
        if first is None:
            return {"candidates": []}
        passes = [first]
        wider = role_widening.adjacent_roles(state.profile.target_roles)
        if wider and len(first.ranked.candidates) < api_settings.match_widen_below:
            try:
                second = await _discover_pass(
                    state,
                    client,
                    wanted=wanted,
                    saved=existing,
                    skip=existing | first.domains,
                    live=live,
                    search_roles=wider,
                    pass_name=".widened",
                )
            except match_discovery.DiscoveryFailed:
                # Only a wider look failed: the matches already found stand.
                if not first.ranked.candidates:
                    raise
                second = None
                first = replace(first, warnings=[*first.warnings, WIDER_SEARCH_FAILED_WARNING])
                passes = [first]
            if second is not None:
                passes.append(second)
    finally:
        await client.aclose()

    ranked = passes[0].ranked
    rejected = passes[0].rejected
    for extra in passes[1:]:
        ranked = match_discovery.merge_ranked(ranked, extra.ranked, wanted=wanted)
        rejected = _add(rejected, extra.rejected)
    result: dict[str, Any] = {
        "candidates": ranked.candidates,
        "spare_candidates": ranked.spares,
        "rejected": rejected,
        "search_warnings": list(dict.fromkeys(w for p in passes for w in p.warnings)),
        "timings": [t for p in passes for t in p.timings],
    }
    if not ranked.candidates:
        result["suggestions"] = match_suggestions.suggest(state.profile, rejected)
    result["widen_options"] = match_widen.options(state.profile, rejected, state.widen)
    result["nudges"] = [
        {"text": c.text, "action": c.action}
        for c in coach.nudges_for("matching", state.profile, rejected)
    ]
    return result


@logged_step("discover_candidates")
async def discover_candidates(state: CompanyMatchState) -> dict[str, Any]:
    if api_settings.match_discovery_backend == "sourcing":
        return await _discover_via_sourcing(state)
    if state.provider is None:
        raise RuntimeError("legacy match discovery needs an LLM provider")
    hits = await _collect_hits(state.search_queries)
    if not hits:
        return {"candidates": []}

    extracted = await state.provider.generate_structured(
        _EXTRACT_PROMPT.format(
            target_roles=", ".join(state.profile.target_roles) or "not given",
            skills=", ".join(state.profile.skills) or "not given",
            work_preference=", ".join(state.profile.work_preference) or "not given",
            location=state.profile.location or "not given",
            hits=_format_hits(hits),
        ),
        ExtractedPostings,
    )

    # Resolved concurrently, not one-at-a-time in a loop - a fresh Olostep
    # call per posting with no concurrency is the N+1 pattern code-standards
    # §12 rules out. Bounded above the target count since some will fail to
    # resolve or dedupe away.
    attempted = extracted.postings[: settings.match_default_company_count * 3]
    resolved_domains = await asyncio.gather(*(_resolve_domain(posting) for posting in attempted))

    existing_domains = await matching_service.list_existing_company_domains(
        state.db, user_id=state.user_id, goal_id=state.goal_id
    )
    seen_this_run: set[str] = set()
    candidates: list[MatchCandidate] = []

    for posting, domain in zip(attempted, resolved_domains, strict=True):
        if len(candidates) >= settings.match_default_company_count:
            break
        if domain is None or domain in existing_domains or domain in seen_this_run:
            continue
        seen_this_run.add(domain)
        candidates.append(
            MatchCandidate(
                domain=domain,
                matched_role_title=posting.role_title,
                matched_role_url=posting.source_url,
                matched_posted_text=posting.posted_text,
            )
        )

    return {"candidates": candidates}
