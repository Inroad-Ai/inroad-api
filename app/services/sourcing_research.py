"""Company research through inroad-sourcing, mapped onto the CompanyDossier the
product already stores and renders. Sourcing does the fetching and extraction
in its own worker; this only submits, waits, and translates.

Three sourcing runs make one dossier: the website research run first (its
discovery is what the other two reuse), then company signals (news) and
people in parallel. Signals or people failing never fails the dossier - it
is recorded, and the research result stands. Fields nothing produced (the
synthesized narrative beyond what a fact states) stay empty, never guessed."""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from app.core.settings import settings
from app.schemas.dossier import (
    ApplyUrlState,
    CompanyDossier,
    CompanyProfile,
    CompanySignal,
    HiringResult,
    HomepageResult,
    NewsItem,
    NewsResult,
    PeopleResult,
    Person,
    PersonRole,
    ProviderUsage,
    ResearchCoverage,
    RolePosting,
    SourcedEvidence,
    SourcedFact,
    SourcedLeader,
    SourceDocumentRef,
    SourcedPerson,
    SourcedProduct,
)
from app.schemas.sourcing import (
    DossierFactV2,
    SourcingCollectionRun,
    SourcingPeopleList,
    SourcingPerson,
    SourcingResearchDossier,
    SourcingResearchResults,
    SourcingResearchRun,
    SourcingRunStatus,
    SourcingSignal,
    SourcingSignalList,
)
from app.services.sourcing_client import (
    SourcingAuthError,
    SourcingClient,
    SourcingConflict,
    SourcingDisabled,
    SourcingError,
    SourcingNotConfigured,
    SourcingRunNotFound,
)

# Failures that are the deployment's, not one domain's (pipelines re-raise these).
SYSTEMIC_FAILURES = (SourcingNotConfigured, SourcingAuthError)


logger = logging.getLogger(__name__)

ProgressCallback = Callable[[dict[str, str]], None]

# Sourcing's retryable failures (its RETRYABLE_ERROR_CODES): the run was
# interrupted, not refused, so asking again under the same id is safe.
RETRYABLE_FAILURES = frozenset(
    {"deadline_exceeded", "interrupted", "abandoned", "dispatch_failed", "dispatch_lost"}
)
NEWS_NOT_COLLECTED = "not collected by the sourcing research backend"
COLLECTION_TIMEOUT_SECONDS = 180.0
SIGNAL_LABELS = {
    "funding": "Funding",
    "acquisition": "Acquisition",
    "leadership_change": "Leadership change",
    "hiring_announcement": "Hiring announcement",
    "expansion": "Expansion",
    "partnership": "Partnership",
    "product_launch": "Product launch",
    "layoff": "Layoff",
}
HIRING_NOT_STATED = "no hiring statement found on the pages fetched"
_NOT_HIRING = re.compile(r"\b(not (currently )?hiring|no (open|current) (roles|positions))\b", re.I)
_COMPANY_SOURCES = ("homepage", "hiring")
_REUSABLE_COVERAGE = frozenset({"found_verified", "found_uncertain"})


class SourcingResearchFailed(Exception):
    """Carries sourcing's error code at most."""


def request_id_for(domain: str, *, now: datetime | None = None, refresh: bool = False) -> str:
    """Public company data, so every user asking about a domain within the
    same hour shares one sourcing run: a double submit, a second tab or a
    second user never starts duplicate work. Per-user data never goes to
    sourcing. Older fresh research is reused by sourcing itself
    (max_age_seconds). A forced refresh gets its own id per ten minutes:
    repeated clicks (and a reconnecting browser) share one run."""
    moment = now or datetime.now(UTC)
    if refresh:
        return (
            f"company-research:{domain}:refresh:{moment.strftime('%Y%m%d%H')}{moment.minute // 10}"
        )
    return f"company-research:{domain}:{moment.strftime('%Y%m%d%H')}"


async def run_sourcing_research(
    domain: str,
    *,
    client: SourcingClient,
    on_progress: ProgressCallback | None = None,
    timeout: float = 420.0,
    poll_interval: float = 2.0,
    collect_timeout: float = COLLECTION_TIMEOUT_SECONDS,
    now: datetime | None = None,
    refresh: bool = False,
    max_age_seconds: int | None = None,
    on_run: Callable[[str], Awaitable[None]] | None = None,
    request_id: str | None = None,
    previous: CompanyDossier | None = None,
) -> CompanyDossier:
    """`max_age_seconds` lets sourcing answer with research it finished
    within that window (None: settings' default; a refresh sends 0, which
    still reuses a run already in flight). `on_run` is told the sourcing
    run id as soon as it is known, so a caller can record it durably."""
    emit = on_progress or (lambda _event: None)
    started = time.monotonic()
    emit({"type": "phase", "phase": "gathering"})

    moment = now or datetime.now(UTC)
    age = settings.research_max_age_seconds if max_age_seconds is None else max_age_seconds
    reusable = {
        source: _can_reuse(previous, source, now=moment, max_age_seconds=age)
        for source in (*_COMPANY_SOURCES, "news", "people")
    }
    company_reusable = all(reusable[source] for source in _COMPANY_SOURCES) and not refresh
    retrying_existing_result = previous is not None and (
        not company_reusable or not reusable["news"] or not reusable["people"]
    )
    # Retrying an incomplete source needs a new collection request id; using
    # the original hourly id would simply reattach to its previous failure.
    source_request_id = (
        request_id
        if request_id is not None and (refresh or not retrying_existing_result)
        else request_id_for(domain, now=moment, refresh=refresh or retrying_existing_result)
    )

    if company_reusable:
        assert previous is not None
        dossier = previous.model_copy(deep=True)
        dossier.research_reused = True
        dossier.stage_ms["research"] = 0
        for source in _COMPANY_SOURCES:
            emit({"type": "source", "source": source, "status": "done"})
    else:
        # A partial/stale company result gets a real fresh attempt rather than
        # being served back by sourcing's 24-hour shared cache.
        for source in _COMPANY_SOURCES:
            emit({"type": "source", "source": source, "status": "pending"})
        base_refresh = refresh or previous is not None
        run = await client.submit_research(
            domain,
            source_request_id,
            max_age_seconds=0 if base_refresh else age,
        )
        if on_run is not None:
            await on_run(str(run.id))
        if run.status is SourcingRunStatus.failed:
            run = await _retry_if_allowed(client, run)
        if not run.is_terminal:
            run = await client.wait_for_run(run.id, poll_interval=poll_interval, timeout=timeout)
        if run.status is SourcingRunStatus.failed:
            code = run.error.code if run.error else "unknown"
            logger.warning("sourcing research %s failed: %s", run.id, code)
            raise SourcingResearchFailed(code)

        dossier = await _fetch_dossier(client, domain, run)
        dossier.research_reused = run.reused
        dossier.stage_ms["research"] = int((time.monotonic() - started) * 1000)
        _preserve_successful_company_result(previous, dossier, now=moment, max_age_seconds=age)
        for source in _COMPANY_SOURCES:
            _emit_source(emit, dossier, source)

    collection_tasks: list[Awaitable[tuple[str, _Outcome]]] = []
    if reusable["news"] and not refresh:
        _preserve_category(previous, dossier, "news")
        emit({"type": "source", "source": "news", "status": "done"})
    else:
        emit({"type": "source", "source": "news", "status": "pending"})
        collection_tasks.append(
            _named_collection(
                "news",
                _collect(
                    "signals",
                    lambda: _signals(
                        client, domain, source_request_id, poll_interval, collect_timeout
                    ),
                    dossier,
                ),
            )
        )
    if reusable["people"] and not refresh:
        _preserve_category(previous, dossier, "people")
        emit({"type": "source", "source": "people", "status": "done"})
    else:
        emit({"type": "source", "source": "people", "status": "pending"})
        collection_tasks.append(
            _named_collection(
                "people",
                _collect(
                    "people",
                    lambda: _people(
                        client, domain, source_request_id, poll_interval, collect_timeout
                    ),
                    dossier,
                ),
            )
        )

    for name, outcome in await asyncio.gather(*collection_tasks):
        if name == "news":
            apply_signals(dossier, outcome)
        else:
            apply_people(dossier, outcome)
        _emit_source(emit, dossier, name)
    _collection_coverage(dossier)

    dossier.partial = bool(dossier.errors or dossier.partial_failures)
    dossier.elapsed_ms = int((time.monotonic() - started) * 1000)
    emit({"type": "phase", "phase": "creating_brief"})
    return dossier


async def _named_collection(name: str, work: Awaitable[_Outcome]) -> tuple[str, _Outcome]:
    return name, await work


def _can_reuse(
    dossier: CompanyDossier | None, source: str, *, now: datetime, max_age_seconds: int
) -> bool:
    if dossier is None:
        return False
    coverage = dossier.coverage.get(source)
    if coverage is None or coverage.status not in _REUSABLE_COVERAGE:
        return False
    if coverage.fresh_until is not None:
        return coverage.fresh_until > now
    if dossier.researched_at is None:
        return False
    return dossier.researched_at + timedelta(seconds=max_age_seconds) > now


def _preserve_category(
    previous: CompanyDossier | None, dossier: CompanyDossier, category: str
) -> None:
    if previous is None:
        return
    if category == "news":
        dossier.news, dossier.signals = previous.news, previous.signals
    elif category == "people":
        dossier.people, dossier.sourced_people = previous.people, previous.sourced_people
    else:
        raise ValueError(f"Unsupported research category: {category}")
    if category in previous.coverage:
        dossier.coverage[category] = previous.coverage[category]
    dossier.errors.pop(category, None)
    dossier.not_collected.pop(category, None)


def _preserve_successful_company_result(
    previous: CompanyDossier | None,
    dossier: CompanyDossier,
    *,
    now: datetime,
    max_age_seconds: int,
) -> None:
    """A failed retry never erases a still-fresh website result."""
    if previous is None or not all(
        _can_reuse(previous, source, now=now, max_age_seconds=max_age_seconds)
        for source in _COMPANY_SOURCES
    ):
        return
    if all(
        _can_reuse(dossier, source, now=now, max_age_seconds=max_age_seconds)
        for source in _COMPANY_SOURCES
    ):
        return
    for field in (
        "homepage",
        "hiring",
        "profile",
        "facts",
        "sources",
        "products",
        "leadership",
    ):
        setattr(dossier, field, getattr(previous, field))
    for source in _COMPANY_SOURCES:
        if source in previous.coverage:
            dossier.coverage[source] = previous.coverage[source]
        dossier.errors.pop(source, None)
        dossier.not_collected.pop(source, None)


def _emit_source(emit: ProgressCallback, dossier: CompanyDossier, source: str) -> None:
    # "not_collected" is not a failure: nothing was there to read, or
    # collection is off. The report says which.
    if source in dossier.errors:
        status = "failed"
    elif source in dossier.not_collected:
        status = "not_collected"
    else:
        status = "done"
    emit({"type": "source", "source": source, "status": status})


_Outcome = tuple[str, Any]  # ("ok", data) | ("error", reason) | ("not_collected", reason)


async def _collect(
    stage: str, work: Callable[[], Awaitable[_Outcome]], dossier: CompanyDossier
) -> _Outcome:
    started = time.monotonic()
    try:
        return await work()
    except SourcingDisabled:
        what = "company news" if stage == "signals" else stage
        return ("not_collected", f"{what} collection is turned off")
    except SourcingError as exc:
        logger.warning("sourcing %s collection failed: %s", stage, type(exc).__name__)
        return ("error", f"{stage} collection failed ({type(exc).__name__})")
    finally:
        dossier.stage_ms[stage] = int((time.monotonic() - started) * 1000)


async def _signals(
    client: SourcingClient, domain: str, request_id: str, poll: float, timeout: float
) -> _Outcome:
    run = await client.submit_signals(domain, request_id)
    run = await _finish(client.get_signal_run, client, run, poll, timeout)
    if run.status is SourcingRunStatus.failed:
        return _failed_run("company news", run)
    return ("ok", await client.list_signals(domain))


async def _people(
    client: SourcingClient, domain: str, request_id: str, poll: float, timeout: float
) -> _Outcome:
    try:
        run = await client.submit_people(domain, request_id)
    except SourcingConflict as exc:
        if "domain_suppressed" in str(exc):
            return ("not_collected", "this company asked not to have its people listed")
        raise
    run = await _finish(client.get_people_run, client, run, poll, timeout)
    if run.status is SourcingRunStatus.failed:
        return _failed_run("people", run)
    return ("ok", await client.list_people(domain))


async def _finish(
    get: Callable[[Any], Awaitable[SourcingCollectionRun]],
    client: SourcingClient,
    run: SourcingCollectionRun,
    poll: float,
    timeout: float,
) -> SourcingCollectionRun:
    if run.is_terminal:
        return run
    return await client.wait_for_collection(get, run.id, poll_interval=poll, timeout=timeout)


def _failed_run(what: str, run: SourcingCollectionRun) -> _Outcome:
    code = run.error.code if run.error else "unknown"
    if code in ("collection_disabled", "no_providers_enabled"):
        return ("not_collected", f"{what} collection is turned off")
    return ("error", f"{what} collection failed ({code})")


def apply_signals(dossier: CompanyDossier, outcome: _Outcome) -> None:
    kind, data = outcome
    dossier.errors.pop("news", None)
    dossier.not_collected.pop("news", None)
    if kind == "error":
        dossier.errors["news"] = data
        return
    if kind == "not_collected":
        dossier.not_collected["news"] = data
        return
    listing: SourcingSignalList = data
    signals = [_signal(signal) for signal in listing.signals]
    signals.sort(key=lambda s: s.date or "", reverse=True)
    dossier.signals = signals
    dossier.news = NewsResult(
        query=dossier.domain,
        count=len(signals),
        items=[
            NewsItem(
                title=f"{SIGNAL_LABELS.get(s.signal_type, s.signal_type)}: {s.title}",
                link=s.url,
                source=s.publisher_host,
                published=s.date,
            )
            for s in signals
        ],
    )


def _signal(signal: SourcingSignal) -> CompanySignal:
    dates = signal.dates or {}
    event = dates.get("event_date") or {}
    published = dates.get("published_at") or {}
    date, kind = (
        (event.get("start"), "event")
        if event.get("start")
        else (published.get("value"), "published")
    )
    excerpt = next((e.excerpt for e in signal.evidence if e.excerpt), None)
    return CompanySignal(
        signal_type=signal.signal_type,
        title=signal.title,
        description=signal.description,
        url=signal.source.url,
        publisher_host=signal.source.publisher_host,
        date=str(date)[:10] if date else None,
        date_kind=kind if date else None,
        claim_source=(signal.provenance or {}).get("claim_source"),
        excerpt=excerpt,
    )


def apply_people(dossier: CompanyDossier, outcome: _Outcome) -> None:
    kind, data = outcome
    dossier.errors.pop("people", None)
    dossier.not_collected.pop("people", None)
    if kind == "error":
        dossier.errors["people"] = data
        return
    if kind == "not_collected":
        dossier.not_collected["people"] = data
        return
    listing: SourcingPeopleList = data
    people: list[Person] = []
    sourced: list[SourcedPerson] = []
    for person in listing.people:
        mapped, evidence = _person(person)
        people.append(mapped)
        sourced.append(evidence)
    dossier.people = PeopleResult(people=people)
    dossier.sourced_people = sourced
    if not people:
        dossier.not_collected["people"] = "no team or leadership page listing people was found"


def _person(person: SourcingPerson) -> tuple[Person, SourcedPerson]:
    affiliation = person.affiliations[0] if person.affiliations else None
    role = affiliation.roles[0] if affiliation and affiliation.roles else None
    evidence = (role.evidence if role and role.evidence else None) or (
        affiliation.evidence if affiliation else []
    )
    first = evidence[0] if evidence else None
    # Only what the company's own page published: never a guessed address.
    email = next(
        (
            c.value
            for c in person.channels
            if c.kind == "email" and (c.origin or "").startswith("page")
        ),
        None,
    )
    linkedin = next(
        (
            c.value
            for c in person.channels
            if c.kind == "profile_link" and "linkedin.com/" in c.value.lower()
        ),
        None,
    )
    return (
        Person(
            name=person.display_name,
            role_category=_role_category(
                role.seniority if role else None, role.function if role else None
            ),
            title=role.title if role else None,
            email=email,
            linkedin_url=linkedin,
            source="company-site",
        ),
        SourcedPerson(
            name=person.display_name,
            title=role.title if role else None,
            kind=affiliation.kind if affiliation else None,
            page_url=first.page_url if first else None,
            excerpt=first.excerpt if first else None,
        ),
    )


def _role_category(seniority: str | None, function: str | None) -> PersonRole:
    if seniority == "founder":
        return PersonRole.founder
    if function == "recruiting":
        return PersonRole.recruiter
    if function == "people":
        return PersonRole.hr
    if seniority in ("c_level", "vp", "head_or_director"):
        return PersonRole.executive
    return PersonRole.employee


async def _retry_if_allowed(
    client: SourcingClient, run: SourcingResearchRun
) -> SourcingResearchRun:
    code = run.error.code if run.error else None
    if code not in RETRYABLE_FAILURES:
        return run
    try:
        return await client.retry_run(run.id)
    except SourcingConflict:
        # Out of attempts, or a concurrent retry already finished it.
        return await client.get_run(run.id)


async def _fetch_dossier(
    client: SourcingClient, domain: str, run: SourcingResearchRun
) -> CompanyDossier:
    """The structured result (v2). A sourcing build without the dossier
    route answers 404; only then is the facts-only /results read instead.
    Explicit and logged, never a silent switch of backend."""
    try:
        return dossier_from_v2(domain, run, await client.get_dossier(run.id))
    except SourcingRunNotFound:
        logger.warning("sourcing has no dossier route; reading /results for run %s", run.id)
        return dossier_from_results(domain, run, await client.get_results(run.id))


_CURRENT = frozenset({"listed_in_latest_complete_scan", "listed_in_latest_scan"})
_FOUND = frozenset({"found_verified", "found_uncertain"})


def dossier_from_v2(
    domain: str, run: SourcingResearchRun, v2: SourcingResearchDossier
) -> CompanyDossier:
    """Maps sourcing's structured result onto the dossier the product stores.
    Narrative fields only ever restate an evidenced fact; a category with
    nothing found stays empty and its coverage says why."""
    by_type: dict[str, list[str]] = {}
    facts = [*v2.overview, *v2.engineering, *v2.hiring.statements]
    for fact in facts:
        text = _text(fact.value)
        if text:
            by_type.setdefault(fact.fact_type, []).append(text)

    coverage = {
        name: ResearchCoverage(
            status=entry.status,
            reason=entry.reason,
            items=entry.items,
            fresh_until=entry.fresh_until,
        )
        for name, entry in v2.coverage.items()
    }
    errors: dict[str, str] = {}
    not_collected: dict[str, str] = {"news": NEWS_NOT_COLLECTED}
    home = next((d for d in v2.documents if d.page_type == "home"), None)
    if home is None:
        errors["homepage"] = "homepage not fetched"

    openings = v2.hiring.openings
    current = [o for o in openings if o.availability in _CURRENT]
    statements = by_type.get("hiring_status", [])
    if current:
        is_hiring: bool | None = True
    elif statements:
        is_hiring = not all(_NOT_HIRING.search(text) for text in statements)
    else:
        # No current listing and no statement: unknown, never "not hiring".
        is_hiring = None
        not_collected["hiring"] = HIRING_NOT_STATED
    careers = v2.hiring.careers_pages[0] if v2.hiring.careers_pages else None
    board = v2.hiring.boards[0] if v2.hiring.boards else None
    hiring = None
    if openings or statements or careers or board:
        hiring = HiringResult(
            is_hiring=is_hiring,
            company_name=v2.company_name,
            # Openings are capped; past the cap the board's own count is the honest one.
            open_roles=(
                None
                if board is None
                else v2.hiring.open_postings
                if v2.hiring.openings_truncated
                else len(current)
            ),
            source=(board.provider if board is not None else "careers-page" if careers else None),
            careers_url=_board_url(board) or careers,
            company_careers_url=careers,
            sample_roles=[o.title for o in current[:10]],
            role_postings=[_posting(o) for o in openings],
            sample_role_descriptions=[
                f"{o.title}: {o.description_excerpt}" for o in current[:5] if o.description_excerpt
            ],
        )

    homepage = None
    if home is not None:
        homepage = HomepageResult(
            url=f"https://{domain}", final_url=home.url, status_code=200, title=home.title
        )
    profile = CompanyProfile(
        what_it_does=_first(by_type, "company_description"),
        problem_solved=_first(by_type, "business_model"),
        introduction=_first(by_type, "mission"),
        tech_stack=sorted(set(by_type.get("technology", []))),
    )
    all_facts = [*v2.overview, *v2.engineering, *v2.hiring.statements]
    all_facts += [
        DossierFactV2(
            fact_type="product",
            value={k: v for k, v in p.model_dump(exclude={"evidence"}).items() if v},
            provider="",
            model="",
            evidence=p.evidence,
        )
        for p in v2.products
    ]
    all_facts += [
        DossierFactV2(
            fact_type="leader",
            value={"name": leader.name, **({"title": leader.title} if leader.title else {})},
            provider="",
            model="",
            evidence=leader.evidence,
        )
        for leader in v2.leadership
    ]
    return CompanyDossier(
        domain=domain,
        research_backend="sourcing",
        sourcing_run_id=str(run.id),
        homepage=homepage,
        hiring=hiring,
        profile=profile if profile.model_dump(exclude_defaults=True) else None,
        facts=[
            SourcedFact(
                fact_type=f.fact_type,
                value=f.value,
                provider=f.provider,
                model=f.model,
                evidence=[
                    SourcedEvidence(source_url=e.source_url, excerpt=e.excerpt) for e in f.evidence
                ],
            )
            for f in all_facts
        ],
        sources=[
            SourceDocumentRef(
                url=d.url, page_type=d.page_type, title=d.title, acquired_via=d.acquired_via
            )
            for d in v2.documents
        ],
        products=[
            SourcedProduct(
                name=p.name,
                description=p.description,
                category=p.category,
                url=p.url,
                source_url=p.evidence[0].source_url if p.evidence else None,
                excerpt=p.evidence[0].excerpt if p.evidence else None,
            )
            for p in v2.products
        ],
        leadership=[
            SourcedLeader(
                name=leader.name,
                title=leader.title,
                source_url=leader.evidence[0].source_url if leader.evidence else None,
                excerpt=leader.evidence[0].excerpt if leader.evidence else None,
            )
            for leader in v2.leadership
        ],
        coverage=coverage,
        researched_at=v2.researched_at,
        provider_usage=[
            ProviderUsage(
                provider=u.provider,
                operation=u.operation,
                requests=u.requests,
                retries=u.retries,
                input_tokens=u.input_tokens,
                output_tokens=u.output_tokens,
                cache_hits=u.cache_hits,
            )
            for u in v2.usage
        ],
        partial_failures=[f.message for f in v2.partial_failures],
        errors=errors,
        not_collected=not_collected,
        partial=bool(errors or v2.partial_failures),
    )


def _board_url(board) -> str | None:
    if board is None:
        return None
    hosts = {
        "greenhouse": "https://boards.greenhouse.io",
        "lever": "https://jobs.lever.co",
        "ashby": "https://jobs.ashbyhq.com",
    }
    host = hosts.get(board.provider)
    return f"{host}/{board.board_token}" if host else None


def _posting(opening) -> RolePosting:
    return RolePosting(
        title=opening.title,
        url=opening.url,
        location=", ".join(opening.locations) or None,
        remote=(opening.workplace_type == "remote") if opening.workplace_type else None,
        department=opening.department,
        employment_type=opening.employment_type,
        posted_at=opening.posted_at,
        # A posting read from the company's own ATS board, linked from its site.
        apply_url_state=ApplyUrlState.board,
        availability=opening.availability,
    )


def _collection_coverage(dossier: CompanyDossier) -> None:
    """People and news come from their own sourcing runs; their coverage is
    stated here in the same terms as the research categories."""
    for name, found in (("people", bool(dossier.sourced_people)), ("news", bool(dossier.signals))):
        if name in dossier.errors:
            dossier.coverage[name] = ResearchCoverage(
                status="collection_failed", reason=dossier.errors[name]
            )
        elif found:
            count = len(dossier.sourced_people) if name == "people" else len(dossier.signals)
            dossier.coverage[name] = ResearchCoverage(
                status="found_verified",
                reason="stated on the company's own pages, with the excerpt",
                items=count,
            )
        else:
            # Not collected (off, suppressed, no page to read) is not "nothing stated".
            if name in dossier.not_collected:
                status, reason = "not_researched", dossier.not_collected[name]
            else:
                status, reason = "not_found", "nothing found on the pages read"
            dossier.coverage[name] = ResearchCoverage(status=status, reason=reason)


def dossier_from_results(
    domain: str, run: SourcingResearchRun, results: SourcingResearchResults
) -> CompanyDossier:
    by_type: dict[str, list[str]] = {}
    for fact in results.facts:
        text = _text(fact.value)
        if text:
            by_type.setdefault(fact.fact_type, []).append(text)

    home = _document(results, "home")
    careers = _document(results, "careers") or _document(results, "jobs")
    # errors: something that should have worked did not. not_collected: this
    # backend does not gather it, or found nothing stating it - unknown, not
    # a failure and never a negative finding.
    errors: dict[str, str] = {}
    not_collected: dict[str, str] = {"news": NEWS_NOT_COLLECTED}
    if home is None:
        errors["homepage"] = "homepage not fetched"
    statements = by_type.get("hiring_status", [])
    if not statements:
        # A careers page alone says nothing about whether roles are open:
        # unknown, never "not hiring".
        not_collected["hiring"] = HIRING_NOT_STATED

    homepage = None
    if home is not None:
        homepage = HomepageResult(
            url=f"https://{domain}", final_url=home.url, status_code=200, title=home.title
        )
    hiring = None
    if statements or careers is not None:
        hiring = HiringResult(
            is_hiring=(
                not all(_NOT_HIRING.search(text) for text in statements) if statements else None
            ),
            source="careers-page" if careers is not None else None,
            careers_url=careers.url if careers is not None else None,
            company_careers_url=careers.url if careers is not None else None,
        )
    profile = CompanyProfile(
        what_it_does=_first(by_type, "company_description"),
        problem_solved=_first(by_type, "business_model"),
        introduction=_first(by_type, "mission"),
        tech_stack=sorted(set(by_type.get("technology", []))),
    )
    return CompanyDossier(
        domain=domain,
        research_backend="sourcing",
        sourcing_run_id=str(run.id),
        homepage=homepage,
        hiring=hiring,
        profile=profile if profile.model_dump(exclude_defaults=True) else None,
        facts=[
            SourcedFact(
                fact_type=fact.fact_type,
                value=fact.value,
                provider=fact.provider,
                model=fact.model,
                evidence=[
                    SourcedEvidence(source_url=item.source_url, excerpt=item.excerpt)
                    for item in fact.evidence
                ],
            )
            for fact in results.facts
        ],
        sources=[
            SourceDocumentRef(
                url=doc.url, page_type=doc.page_type, title=doc.title, acquired_via=doc.acquired_via
            )
            for doc in results.documents
        ],
        errors=errors,
        not_collected=not_collected,
        partial=bool(errors),
    )


def _document(results: SourcingResearchResults, page_type: str):
    return next((doc for doc in results.documents if doc.page_type == page_type), None)


def _text(value: dict) -> str | None:
    text = value.get("text") or value.get("name")
    return text.strip() if isinstance(text, str) and text.strip() else None


def _first(by_type: dict[str, list[str]], fact_type: str) -> str | None:
    values = by_type.get(fact_type)
    return values[0] if values else None


async def research_via_sourcing(
    domain: str,
    *,
    on_progress: ProgressCallback | None = None,
    refresh: bool = False,
    on_run: Callable[[str], Awaitable[None]] | None = None,
    request_id: str | None = None,
    previous: CompanyDossier | None = None,
) -> CompanyDossier:
    """Entry point for the research routes when INROAD_RESEARCH_BACKEND is
    "sourcing". The client signs its own A-03 tokens; nothing here reaches
    the browser."""
    client = SourcingClient.from_settings()
    try:
        return await run_sourcing_research(
            domain,
            client=client,
            on_progress=on_progress,
            timeout=settings.sourcing_research_timeout_seconds,
            refresh=refresh,
            on_run=on_run,
            request_id=request_id,
            previous=previous,
        )
    finally:
        await client.aclose()
