"""Stage 1: independent lookups, run concurrently under their own deadlines,
wall time is the slowest call, not the sum. Stage 2: one LLM synthesis call
over whatever Stage 1 produced, forced sequential since it needs that output
as input."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID

import httpx

from app.core.config import settings
from app.core.llm.base import BaseLLMProvider
from app.db.cache import cache, restricted_cache
from app.db.history import history
from app.schemas.dossier import CompanyDossier, ResearchCoverage
from app.services.connectors.enrichment import enrich_missing_contacts
from app.services.hiring import check_hiring, enrich_careers_page_roles
from app.services.homepage import fetch_homepage, needs_translation, translate_homepage_to_english
from app.services.linkedin import fetch_linkedin_company
from app.services.news import fetch_news
from app.services.people import find_company_people
from app.services.sources.registry import capabilities_for_source
from app.services.sources.verify import verify_apply_urls
from app.services.synthesis import synthesize_profile
from app.utils.http_client import get_public_web_client

logger = logging.getLogger(__name__)


def _describe(exc: BaseException) -> str:
    if isinstance(exc, (TimeoutError, asyncio.TimeoutError)):
        return f"timed out after {settings.service_timeout:g}s"
    if isinstance(exc, httpx.HTTPStatusError):
        return f"upstream returned {exc.response.status_code}"
    if isinstance(exc, httpx.ConnectTimeout):
        return "connection timed out"
    if isinstance(exc, httpx.ConnectError):
        return "could not connect"
    if isinstance(exc, httpx.HTTPError):
        return f"request failed: {type(exc).__name__}"
    return f"{type(exc).__name__}: {exc}"


async def _run_tool(
    name: str,
    call: Callable[[], Awaitable[Any]],
    results: dict[str, Any],
    errors: dict[str, str],
    *,
    timeout: float | None = None,
    result_key: str | None = None,
    on_progress: Callable[[dict[str, str]], None] | None = None,
) -> None:
    """Never raises: TaskGroup cancels every sibling the moment one child
    does, so a failure is recorded and the dossier comes back partial.
    `result_key` lets a follow-up step (e.g. enriching an already-collected
    result) write back under that result's key instead of its own name."""
    budget = timeout if timeout is not None else settings.service_timeout
    started = time.perf_counter()
    finished = False
    try:
        async with asyncio.timeout(budget):
            results[result_key or name] = await call()
        finished = True
    except TimeoutError:
        errors[name] = f"timed out after {budget:g}s"
        finished = True
        logger.warning("tool %s timed out", name)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 - deliberate catch-all, see docstring
        errors[name] = _describe(exc)
        finished = True
        logger.warning("tool %s failed: %s", name, exc)
    finally:
        logger.info("tool %s took %.0fms", name, (time.perf_counter() - started) * 1000)
        if finished and on_progress is not None:
            on_progress(
                {"type": "source", "source": name, "status": "failed" if name in errors else "done"}
            )


async def run_research(
    domain: str,
    client: httpx.AsyncClient | None = None,
    *,
    use_cache: bool = True,
    user_id: UUID | None = None,
    provider: BaseLLMProvider | None = None,
    enrichment_credentials: dict[str, str] | None = None,
    on_progress: Callable[[dict[str, str]], None] | None = None,
) -> CompanyDossier:
    """`provider` is optional so tests that don't care about synthesis don't
    need one; every real caller supplies it via get_llm_provider. With none
    given, Stage 2 is skipped and profile stays null.

    `enrichment_credentials` (provider name -> decrypted token/key) is
    resolved by the caller (routers/companies.py, via
    connectors.enrichment.resolve_credentials) rather than a db session
    being threaded through here: run_research takes no db session today, and
    plenty of existing tests exercise it without one."""
    started = time.perf_counter()

    def emit(event: dict[str, str]) -> None:
        if on_progress is not None:
            try:
                on_progress(event)
            except Exception:  # noqa: BLE001 - reporting progress must not interrupt research
                logger.exception("research progress callback failed")

    cached = cache.get(domain) if use_cache else None
    if cached is not None and not cached.partial:
        logger.info("cache hit for %s", domain)
        for source in ("homepage", "news", "hiring"):
            emit({"type": "source", "source": source, "status": "done"})
        dossier, enrichment_called = await _with_caller_enrichment(
            cached, user_id=user_id, credentials=enrichment_credentials
        )
        # Copy, not mutate: the cached object is shared with every future
        # hit and with the history log.
        return dossier.model_copy(
            update={
                "from_cache": not enrichment_called,
                "elapsed_ms": int((time.perf_counter() - started) * 1000),
            }
        )

    emit({"type": "phase", "phase": "gathering"})
    results: dict[str, Any] = {}
    errors: dict[str, str] = {}

    # A previous run that came back partial still has its succeeded sources
    # seeded here, so only what actually failed gets attempted again below -
    # retrying a source that already has a good answer wastes an Olostep call
    # for hiring/linkedin and just re-does work for nothing on homepage/news.
    # A clean cache miss (cached is None) seeds nothing, so every source
    # below runs, same as before this existed.
    if cached is not None:
        for key in ("homepage", "news", "hiring"):
            if key not in cached.errors and getattr(cached, key) is not None:
                results[key] = getattr(cached, key)
                emit({"type": "source", "source": key, "status": "done"})

    # hiring now also probes Indeed/Glassdoor/LinkedIn Jobs via Olostep
    # internally, so it needs Olostep's longer timeout tier, not the plain-
    # HTTP one homepage/news run under.
    all_tools: dict[str, tuple[Callable[[], Awaitable[Any]], float | None]] = {
        "homepage": (lambda: fetch_homepage(domain, client), None),
        "news": (lambda: fetch_news(domain, client), None),
        "hiring": (lambda: check_hiring(domain, client), settings.olostep_timeout),
    }
    tools = {name: tool for name, tool in all_tools.items() if name not in results}

    if tools:
        try:
            async with asyncio.timeout(settings.total_timeout):
                async with asyncio.TaskGroup() as tg:
                    for name, (call, timeout) in tools.items():
                        tg.create_task(
                            _run_tool(
                                name,
                                call,
                                results,
                                errors,
                                timeout=timeout,
                                on_progress=emit if on_progress is not None else None,
                            ),
                            name=name,
                        )
        except TimeoutError:
            for name in tools:
                if name not in results:
                    errors.setdefault(name, "cancelled by overall request timeout")
                    emit({"type": "source", "source": name, "status": "failed"})
            logger.error("overall research timeout for %s", domain)

    # Own-language homepages (a site that serves Arabic/CJK/etc. regardless
    # of our Accept-Language header, usually by IP geolocation) get their
    # title/description/headings translated before anything downstream - the
    # profile page and the job board both display these fields raw. Skipped
    # entirely for the common English-site case: needs_translation is a
    # script check, no LLM call spent finding out there's nothing to do.
    homepage_result = results.get("homepage")
    if provider is not None and homepage_result is not None and needs_translation(homepage_result):
        await _run_tool(
            "homepage-translation",
            lambda: translate_homepage_to_english(homepage_result, provider),
            results,
            errors,
            timeout=settings.olostep_timeout,
            result_key="homepage",
        )
        homepage_result = results.get("homepage")

    # LinkedIn depends on the URL homepage found, so it can't join the group
    # above - it runs after, under its own Olostep budget, and is skipped
    # entirely (not an error) when homepage failed or found no LinkedIn link.
    web_client = client or get_public_web_client()
    linkedin_url = homepage_result.linkedin_url if homepage_result else None
    if linkedin_url:
        await _run_tool(
            "linkedin",
            lambda: fetch_linkedin_company(linkedin_url),
            results,
            errors,
            timeout=settings.olostep_timeout,
        )

    # People at the company - founders, execs, HR, recruiters - read off the
    # company's own team page, with a LinkedIn-search fallback. Independent
    # of every other step here: only needs the domain and a provider, not
    # anything Stage 1 or LinkedIn discovered. The hiring result's own
    # company_name (when available) is a better search hint than a
    # domain-guessed one, same reasoning check_hiring already applies.
    if provider is not None:
        hiring_for_hint = results.get("hiring")
        company_name_hint = hiring_for_hint.company_name if hiring_for_hint else None
        await _run_tool(
            "people",
            lambda: find_company_people(
                domain, company_name_hint, provider, web_client, homepage_result
            ),
            results,
            errors,
            timeout=settings.people_timeout,
        )

    # A careers-page hiring source only confirmed a keyword hit, no role
    # titles - same dependency shape as LinkedIn above, it needs what an
    # earlier step found (the careers_url) and a provider to extract with.
    hiring_result = results.get("hiring")
    if (
        provider is not None
        and hiring_result is not None
        and hiring_result.source == "careers-page"
        and hiring_result.careers_url
    ):
        await _run_tool(
            "careers-roles",
            lambda: enrich_careers_page_roles(hiring_result, provider),
            results,
            errors,
            timeout=settings.careers_roles_timeout,
            result_key="hiring",
        )

    # Last, so it sees whatever hiring finally settled on - including the
    # careers-page enrichment above, which replaces role_postings wholesale.
    # Records a verdict per posting and changes no url: acting on the verdict
    # is a separate step, so it can be measured against real boards first.
    hiring_result = results.get("hiring")
    if hiring_result is not None and hiring_result.role_postings:
        capabilities = capabilities_for_source(hiring_result.source)
        if capabilities is not None:
            await _run_tool(
                "apply-url-check",
                lambda: verify_apply_urls(hiring_result, capabilities, web_client),
                results,
                errors,
                result_key="hiring",
            )

    profile = None
    emit({"type": "phase", "phase": "creating_brief"})
    if provider is not None:
        try:
            profile = await synthesize_profile(
                homepage=results.get("homepage"),
                linkedin=results.get("linkedin"),
                hiring=results.get("hiring"),
                news=results.get("news"),
                provider=provider,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - a bad profile must not fail the dossier
            errors["profile"] = _describe(exc)
            logger.warning("profile synthesis failed for %s: %s", domain, exc)

    shared = CompanyDossier(
        domain=domain,
        homepage=results.get("homepage"),
        news=results.get("news"),
        hiring=results.get("hiring"),
        linkedin=results.get("linkedin"),
        people=results.get("people"),
        profile=profile,
        errors=errors,
        partial=bool(errors),
        from_cache=False,
    )

    # Partial dossiers get cached too: retrying a dead site on every request
    # for an hour is worse than serving one with its errors map filled in.
    # A slower concurrent run that came back partial must not replace a
    # complete entry another request stored in the meantime.
    if use_cache:
        current = cache.get(domain)
        if current is None or current.partial or not shared.partial:
            cache.set(domain, shared)

    dossier, _ = await _with_caller_enrichment(
        shared, user_id=user_id, credentials=enrichment_credentials
    )
    dossier = dossier.model_copy(update={"elapsed_ms": int((time.perf_counter() - started) * 1000)})

    history.add(user_id, dossier)

    return dossier


def _restricted_cache_key(
    user_id: UUID | None, domain: str, credentials: dict[str, str]
) -> str | None:
    """Provider names only, never the credential values. No user, no key:
    without an owner there is nothing to isolate a cached result to."""
    if user_id is None:
        return None
    return f"{user_id}:{domain}:{'+'.join(sorted(credentials))}"


async def _with_caller_enrichment(
    shared: CompanyDossier,
    *,
    user_id: UUID | None,
    credentials: dict[str, str] | None,
) -> tuple[CompanyDossier, bool]:
    """Apollo/Hunter results belong to the caller's own provider account, so
    they are applied on top of the shared public dossier per request and
    never written into `cache`. Returns (dossier, whether a provider was
    called). Enrichment reads nothing but `people`, which is why it can run
    after the shared pipeline instead of inside it."""
    people = shared.people
    if not credentials:
        return shared.model_copy(
            update={
                "coverage": {
                    **shared.coverage,
                    "private_enrichment": ResearchCoverage(
                        status="not_researched",
                        reason="Connect Apollo or Hunter to enrich private contact details.",
                    ),
                }
            }
        ), False
    if people is None:
        return shared.model_copy(
            update={
                "coverage": {
                    **shared.coverage,
                    "private_enrichment": ResearchCoverage(
                        status="not_researched",
                        reason="No public people were available to enrich.",
                    ),
                }
            }
        ), False
    if all(person.email for person in people.people):
        return shared.model_copy(
            update={
                "coverage": {
                    **shared.coverage,
                    "private_enrichment": ResearchCoverage(
                        status="found_verified",
                        reason="All saved contacts already have an email address.",
                        items=len(people.people),
                    ),
                }
            }
        ), False

    key = _restricted_cache_key(user_id, shared.domain, credentials)
    entry = restricted_cache.get(key) if key else None
    # Only reuse an overlay computed against this exact shared entry: a
    # refreshed entry may list different people.
    if entry is not None and entry[0] is shared:
        enriched_people = entry[1]
        return shared.model_copy(
            update={
                "people": enriched_people,
                "coverage": {
                    **shared.coverage,
                    "private_enrichment": ResearchCoverage(
                        status="found_verified",
                        reason="Private contact enrichment is current.",
                        items=sum(1 for person in enriched_people.people if person.email),
                    ),
                },
            }
        ), False

    results: dict[str, Any] = {}
    errors: dict[str, str] = {}
    company_name_hint = shared.hiring.company_name if shared.hiring else None
    await _run_tool(
        "contact-enrichment",
        lambda: enrich_missing_contacts(people, shared.domain, company_name_hint, credentials),
        results,
        errors,
        timeout=settings.contact_enrichment_timeout,
        result_key="people",
    )
    if "people" in results:
        enriched_people = results["people"]
        if key is not None:
            restricted_cache.set(key, (shared, enriched_people))
        return shared.model_copy(
            update={
                "people": enriched_people,
                "coverage": {
                    **shared.coverage,
                    "private_enrichment": ResearchCoverage(
                        status="found_verified",
                        reason="Private contact enrichment completed for this user.",
                        items=sum(1 for person in enriched_people.people if person.email),
                    ),
                },
            }
        ), True

    merged_errors = {**shared.errors, **errors}
    reason = errors.get("contact-enrichment", "Private contact enrichment failed.")
    return shared.model_copy(
        update={
            "errors": merged_errors,
            "partial": True,
            "coverage": {
                **shared.coverage,
                "private_enrichment": ResearchCoverage(status="collection_failed", reason=reason),
            },
        }
    ), True


async def apply_caller_enrichment(
    shared: CompanyDossier, *, user_id: UUID | None, credentials: dict[str, str] | None
) -> CompanyDossier:
    """The per-user Apollo/Hunter overlay on a shared dossier, for callers
    outside this pipeline (the sourcing backend's people come back shared)."""
    dossier, _called = await _with_caller_enrichment(
        shared, user_id=user_id, credentials=credentials
    )
    return dossier


def get_recent_history(user_id: UUID) -> list[CompanyDossier]:
    """Newest first, in-memory only, so this empties on restart. Scoped to one
    user: history is user data and there is no other authorization boundary."""
    return history.recent(user_id)
