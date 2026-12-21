"""Client for inroad-sourcing's company-research API, for service-to-service
use only. Used by services/sourcing_research.py when INROAD_RESEARCH_BACKEND
is "sourcing"; otherwise product research runs through services/research.py.
Every request carries an A-03 bearer token from a
ServiceTokenProvider (core/service_tokens.py's signer by default), and the
client cannot be built from settings without a service key."""

from __future__ import annotations

import asyncio
import inspect
import logging
import time
from collections.abc import Awaitable, Callable
from datetime import date
from typing import Any, TypeVar
from urllib.parse import quote, urlencode
from uuid import UUID

import httpx
from pydantic import BaseModel, TypeAdapter, ValidationError
from tenacity import (
    AsyncRetrying,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from app.core.service_tokens import (
    ServiceTokenProvider,
    ServiceTokenSigner,
    ServiceTokensNotConfigured,
)
from app.core.settings import settings
from app.schemas.discover import DiscoverQueryOut
from app.schemas.sourcing import (
    SourcingCollectionRun,
    SourcingCompanyBackersList,
    SourcingCompanyProfile,
    SourcingDiscoveryRequest,
    SourcingDiscoveryRun,
    SourcingFundingRounds,
    SourcingJobIndexResult,
    SourcingOpportunities,
    SourcingOpportunityRequest,
    SourcingPeopleList,
    SourcingResearchDossier,
    SourcingResearchRequest,
    SourcingResearchResults,
    SourcingResearchRun,
    SourcingSignalList,
)
from app.utils.domain import is_valid_domain, normalize_domain

logger = logging.getLogger(__name__)
_ModelT = TypeVar("_ModelT", bound=BaseModel)
_CARDS = TypeAdapter(list[DiscoverQueryOut])
_JOBS = TypeAdapter(list[SourcingJobIndexResult])
_Run = TypeVar("_Run", SourcingResearchRun, SourcingCollectionRun, SourcingDiscoveryRun)

SOURCING_AUDIENCE = "inroad-sourcing"
SCOPE_RESEARCH_COLLECT = "research:collect"
SCOPE_RESEARCH_READ = "research:read"
SCOPE_SIGNALS_COLLECT = "signals:collect"
SCOPE_SIGNALS_READ = "signals:read"
SCOPE_PEOPLE_COLLECT = "people:collect"
SCOPE_PEOPLE_READ = "people:read"

# Status reads start fast and back off: a fixed 2 s cost every short stage up
# to 2 s (2026-10-31 matching baseline), a fixed short one multiplies the read
# load by every run a match waits on at once.
POLL_START_SECONDS = 0.25
POLL_INTERVAL_SECONDS = 2.0
_RETRYABLE_STATUSES = frozenset({429, 500, 502, 503, 504})
# 503s that mean "turned off", not "try again".
_DISABLED_CODES = frozenset(
    {
        "discovery_disabled",
        "opportunity_index_disabled",
        "people_collection_disabled",
        "no_people_providers_enabled",
        "people_read_disabled",
        "signal_collection_disabled",
        "no_signal_providers_enabled",
    }
)
# The structured research result version this service maps.
DOSSIER_SCHEMA_VERSION = 2


class SourcingError(Exception):
    """Messages carry sourcing's error code at most, never a response body."""


class SourcingNotConfigured(SourcingError):
    pass


class SourcingAuthError(SourcingError):
    pass


class SourcingRequestRejected(SourcingError):
    pass


class SourcingConflict(SourcingError):
    pass


class SourcingRunNotFound(SourcingError):
    pass


class SourcingUnavailable(SourcingError):
    pass


class SourcingProtocolError(SourcingError):
    pass


class SourcingWaitTimeout(SourcingError):
    pass


class SourcingDisabled(SourcingError):
    """The feature is turned off in sourcing: not an outage, so not retried."""


class _Retryable(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _error_code(response: httpx.Response) -> str:
    try:
        error = response.json().get("error") or {}
        code = error.get("code")
    except (ValueError, AttributeError):
        return f"http_{response.status_code}"
    return code if isinstance(code, str) and code else f"http_{response.status_code}"


class SourcingClient:
    def __init__(
        self,
        base_url: str,
        token_provider: ServiceTokenProvider,
        *,
        http: httpx.AsyncClient | None = None,
        connect_timeout: float = 3.0,
        read_timeout: float = 10.0,
        max_attempts: int = 3,
        backoff_seconds: float = 0.5,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        if not base_url.startswith(("https://", "http://")):
            raise SourcingNotConfigured("sourcing base URL must be http(s)")
        self._base_url = base_url.rstrip("/")
        self._token_provider = token_provider
        # No redirects: a bearer token must not follow one. No environment
        # proxies: they would see it too.
        self._http = http or httpx.AsyncClient(
            timeout=httpx.Timeout(read_timeout, connect=connect_timeout),
            follow_redirects=False,
            trust_env=False,
        )
        self._max_attempts = max_attempts
        self._backoff_seconds = backoff_seconds
        self._sleep = sleep

    @classmethod
    def from_settings(cls, token_provider: ServiceTokenProvider | None = None) -> SourcingClient:
        """Without an explicit provider, signs its own A-03 tokens from the
        configured service key; no key configured means no client."""
        if not settings.sourcing_base_url:
            raise SourcingNotConfigured("INROAD_SOURCING_BASE_URL is not set")
        if token_provider is None:
            try:
                token_provider = ServiceTokenSigner.from_settings()
            except ServiceTokensNotConfigured as exc:
                raise SourcingNotConfigured(str(exc)) from None
        return cls(
            settings.sourcing_base_url,
            token_provider,
            connect_timeout=settings.sourcing_connect_timeout_seconds,
            read_timeout=settings.sourcing_read_timeout_seconds,
            max_attempts=settings.sourcing_max_attempts,
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    async def submit_research(
        self, domain: str, request_id: str, *, max_age_seconds: int | None = None
    ) -> SourcingResearchRun:
        """Safe to retry: sourcing returns the existing run for a request_id it
        has seen, so a lost 202 cannot start a second run. With
        `max_age_seconds`, sourcing may answer with a fresh or in-flight run
        of ours for the domain instead (`reused`), under that run's own id."""
        normalized = normalize_domain(domain)
        if not is_valid_domain(normalized):
            raise SourcingRequestRejected("invalid_domain")
        body = SourcingResearchRequest(
            domain=normalized, request_id=request_id, max_age_seconds=max_age_seconds
        )
        response = await self._send(
            "POST",
            "/v1/company-research",
            scope=SCOPE_RESEARCH_COLLECT,
            json=body.model_dump(exclude_none=True),
            expected=(200, 202),
        )
        run = self._parse_run(response)
        if run.domain != normalized:
            raise SourcingProtocolError("response names a different domain")
        if not run.reused and run.request_id != request_id:
            raise SourcingProtocolError("response names a different request_id")
        return run

    async def get_run(self, run_id: UUID) -> SourcingResearchRun:
        response = await self._send(
            "GET", f"/v1/company-research/{run_id}", scope=SCOPE_RESEARCH_READ, expected=(200,)
        )
        run = self._parse_run(response)
        if run.id != run_id:
            raise SourcingProtocolError("response names a different run")
        return run

    async def get_results(self, run_id: UUID) -> SourcingResearchResults:
        """A completed run's facts, evidence and source pages. SourcingConflict
        until the run is completed."""
        response = await self._send(
            "GET",
            f"/v1/company-research/{run_id}/results",
            scope=SCOPE_RESEARCH_READ,
            expected=(200,),
        )
        try:
            results = SourcingResearchResults.model_validate(response.json())
        except (ValueError, ValidationError):
            raise SourcingProtocolError("response is not research results") from None
        if results.run_id != run_id:
            raise SourcingProtocolError("response names a different run")
        return results

    async def get_dossier(self, run_id: UUID) -> SourcingResearchDossier:
        """The structured result (schema version 2). SourcingConflict until
        the run is completed; SourcingProtocolError for another version."""
        response = await self._send(
            "GET",
            f"/v1/company-research/{run_id}/dossier",
            scope=SCOPE_RESEARCH_READ,
            expected=(200,),
        )
        dossier = self._parse(response, SourcingResearchDossier, "research dossier")
        if dossier.run_id != run_id:
            raise SourcingProtocolError("response names a different run")
        if dossier.schema_version != DOSSIER_SCHEMA_VERSION:
            raise SourcingProtocolError(f"unsupported dossier version {dossier.schema_version}")
        return dossier

    async def submit_discovery(self, request: SourcingDiscoveryRequest) -> SourcingDiscoveryRun:
        response = await self._send(
            "POST",
            "/v1/company-discovery",
            scope=SCOPE_RESEARCH_COLLECT,
            json=request.model_dump(),
            expected=(200, 202),
        )
        run = self._parse(response, SourcingDiscoveryRun, "discovery run")
        if run.request_id != request.request_id:
            raise SourcingProtocolError("response names a different request_id")
        return run

    async def search_opportunities(
        self, request: SourcingOpportunityRequest
    ) -> SourcingOpportunities:
        """Companies sourcing's opportunity index holds evidence for. A read of
        stored public data: nothing is fetched on the other side."""
        response = await self._send(
            "POST",
            "/v1/opportunities/search",
            scope=SCOPE_RESEARCH_READ,
            json=request.model_dump(),
            expected=(200,),
        )
        return self._parse(response, SourcingOpportunities, "opportunity search")

    async def get_discovery(self, run_id: UUID) -> SourcingDiscoveryRun:
        response = await self._send(
            "GET", f"/v1/company-discovery/{run_id}", scope=SCOPE_RESEARCH_READ, expected=(200,)
        )
        run = self._parse(response, SourcingDiscoveryRun, "discovery run")
        if run.id != run_id:
            raise SourcingProtocolError("response names a different run")
        return run

    async def wait_for_discovery(
        self,
        run_id: UUID,
        *,
        poll_interval: float = POLL_INTERVAL_SECONDS,
        timeout: float = 180.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> SourcingDiscoveryRun:
        return await self._poll(
            lambda: self.get_discovery(run_id),
            "discovery",
            max_interval=poll_interval,
            timeout=timeout,
            clock=clock,
        )

    async def retry_run(self, run_id: UUID) -> SourcingResearchRun:
        """Re-offers a run that failed for a retryable reason, under the same
        id. SourcingConflict when sourcing says it is not retryable."""
        response = await self._send(
            "POST",
            f"/v1/company-research/{run_id}/retry",
            scope=SCOPE_RESEARCH_COLLECT,
            expected=(200, 202),
        )
        run = self._parse_run(response)
        if run.id != run_id:
            raise SourcingProtocolError("response names a different run")
        return run

    # --- company signals (news) and people: same shape, own scopes ---------

    async def submit_signals(self, domain: str, request_id: str) -> SourcingCollectionRun:
        return await self._submit_collection(
            "/v1/company-signals", SCOPE_SIGNALS_COLLECT, domain, request_id
        )

    async def get_signal_run(self, run_id: UUID) -> SourcingCollectionRun:
        return await self._get_collection(
            f"/v1/company-signals/runs/{run_id}", SCOPE_SIGNALS_COLLECT, run_id
        )

    async def list_signals(self, domain: str, *, limit: int = 50) -> SourcingSignalList:
        response = await self._send(
            "GET",
            f"/v1/company-signals?{urlencode({'domain': domain, 'limit': limit})}",
            scope=SCOPE_SIGNALS_READ,
            expected=(200,),
        )
        return self._parse(response, SourcingSignalList, "signal list")

    async def company_profile(self, domain: str) -> SourcingCompanyProfile:
        """Name and description read from the company's own homepage. Only a
        domain crosses; SourcingRunNotFound means the site could not be read."""
        normalized = normalize_domain(domain)
        if not is_valid_domain(normalized):
            raise SourcingRequestRejected("invalid_domain")
        response = await self._send(
            "GET",
            f"/v1/company-profile?{urlencode({'domain': normalized})}",
            scope=SCOPE_RESEARCH_READ,
            expected=(200,),
        )
        return self._parse(response, SourcingCompanyProfile, "company profile")

    async def list_funding_rounds(self, *, since: date, limit: int = 100) -> SourcingFundingRounds:
        query = urlencode({"since": since.isoformat(), "limit": limit})
        response = await self._send(
            "GET", f"/v1/funding-rounds?{query}", scope=SCOPE_SIGNALS_READ, expected=(200,)
        )
        return self._parse(response, SourcingFundingRounds, "funding rounds")

    async def company_backers(self, domains: list[str]) -> SourcingCompanyBackersList:
        query = urlencode([("domain", d) for d in domains])
        response = await self._send(
            "GET", f"/v1/company-backers?{query}", scope=SCOPE_SIGNALS_READ, expected=(200,)
        )
        return self._parse(response, SourcingCompanyBackersList, "company backers")

    async def list_domain_queries(self, category: str | None = None) -> list[DiscoverQueryOut]:
        path = "/v1/domain-queries"
        if category:
            path += f"?{urlencode({'category': category})}"
        response = await self._send("GET", path, scope=SCOPE_SIGNALS_READ, expected=(200,))
        try:
            return _CARDS.validate_python(response.json())
        except (ValueError, ValidationError):
            raise SourcingProtocolError("response is not a query list") from None

    async def get_domain_query(self, slug: str) -> DiscoverQueryOut:
        """SourcingRunNotFound when the catalog has no such slug."""
        response = await self._send(
            "GET", f"/v1/domain-queries/{quote(slug, safe='')}", scope=SCOPE_SIGNALS_READ,
            expected=(200,),
        )  # fmt: skip
        return self._parse(response, DiscoverQueryOut, "domain query")

    async def search_job_index(self, params: dict[str, Any]) -> list[SourcingJobIndexResult]:
        """Postings already in the job index that fit a chip's filters."""
        response = await self._send(
            "POST",
            "/v1/job-index/search",
            scope=SCOPE_RESEARCH_READ,
            json=params,
            expected=(200,),
        )
        try:
            return _JOBS.validate_python(response.json()["results"])
        except (ValueError, KeyError, TypeError, ValidationError):
            raise SourcingProtocolError("response is not job index results") from None

    async def submit_people(self, domain: str, request_id: str) -> SourcingCollectionRun:
        return await self._submit_collection(
            "/v1/company-people/runs", SCOPE_PEOPLE_COLLECT, domain, request_id
        )

    async def get_people_run(self, run_id: UUID) -> SourcingCollectionRun:
        return await self._get_collection(
            f"/v1/company-people/runs/{run_id}", SCOPE_PEOPLE_COLLECT, run_id
        )

    async def list_people(self, domain: str, *, limit: int = 50) -> SourcingPeopleList:
        response = await self._send(
            "GET",
            f"/v1/company-people?{urlencode({'domain': domain, 'limit': limit})}",
            scope=SCOPE_PEOPLE_READ,
            expected=(200,),
        )
        return self._parse(response, SourcingPeopleList, "people list")

    async def wait_for_collection(
        self,
        get: Callable[[UUID], Awaitable[SourcingCollectionRun]],
        run_id: UUID,
        *,
        poll_interval: float = POLL_INTERVAL_SECONDS,
        timeout: float = 180.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> SourcingCollectionRun:
        return await self._poll(
            lambda: get(run_id), "run", max_interval=poll_interval, timeout=timeout, clock=clock
        )

    async def _submit_collection(
        self, path: str, scope: str, domain: str, request_id: str
    ) -> SourcingCollectionRun:
        normalized = normalize_domain(domain)
        if not is_valid_domain(normalized):
            raise SourcingRequestRejected("invalid_domain")
        response = await self._send(
            "POST",
            path,
            scope=scope,
            json={"domain": normalized, "request_id": request_id},
            expected=(200, 202),
        )
        run = self._parse(response, SourcingCollectionRun, "collection run")
        if run.request_id != request_id:
            raise SourcingProtocolError("response names a different request_id")
        return run

    async def _get_collection(self, path: str, scope: str, run_id: UUID) -> SourcingCollectionRun:
        response = await self._send("GET", path, scope=scope, expected=(200,))
        run = self._parse(response, SourcingCollectionRun, "collection run")
        if run.id != run_id:
            raise SourcingProtocolError("response names a different run")
        return run

    @staticmethod
    def _parse(response: httpx.Response, model: type[_ModelT], what: str) -> _ModelT:
        try:
            return model.model_validate(response.json())
        except (ValueError, ValidationError):
            raise SourcingProtocolError(f"response is not a {what}") from None

    async def wait_for_run(
        self,
        run_id: UUID,
        *,
        poll_interval: float = POLL_INTERVAL_SECONDS,
        timeout: float = 420.0,
        clock: Callable[[], float] = time.monotonic,
        on_update: Callable[[SourcingResearchRun], None] | None = None,
    ) -> SourcingResearchRun:
        """Polls until the run is completed or failed and returns it either
        way; a failed run is a result to inspect, not an exception.
        `on_update` sees every read, for live progress."""
        return await self._poll(
            lambda: self.get_run(run_id),
            "run",
            max_interval=poll_interval,
            timeout=timeout,
            clock=clock,
            on_read=on_update,
        )

    async def _poll(
        self,
        read: Callable[[], Awaitable[_Run]],
        what: str,
        *,
        max_interval: float,
        timeout: float,
        clock: Callable[[], float],
        on_read: Callable[[_Run], Awaitable[None] | None] | None = None,
    ) -> _Run:
        """Reads until terminal, waiting POLL_START_SECONDS first and doubling
        up to max_interval."""
        deadline = clock() + timeout
        interval = min(POLL_START_SECONDS, max_interval)
        while True:
            run = await read()
            if on_read is not None:
                seen = on_read(run)
                if inspect.isawaitable(seen):
                    await seen
            if run.is_terminal:
                return run
            if clock() + interval > deadline:
                raise SourcingWaitTimeout(f"{what} still {run.status.value}")
            await self._sleep(interval)
            interval = min(interval * 2, max_interval)

    async def _send(
        self,
        method: str,
        path: str,
        *,
        scope: str,
        expected: tuple[int, ...],
        json: dict[str, Any] | None = None,
    ) -> httpx.Response:
        retrying = AsyncRetrying(
            stop=stop_after_attempt(self._max_attempts),
            wait=wait_exponential(multiplier=self._backoff_seconds, max=5.0),
            retry=retry_if_exception_type(_Retryable),
            sleep=self._sleep,
            reraise=True,
        )
        try:
            async for attempt in retrying:
                with attempt:
                    return await self._send_once(
                        method, path, scope=scope, expected=expected, json=json
                    )
        except _Retryable as exc:
            raise SourcingUnavailable(exc.reason) from None
        raise AssertionError("unreachable")  # pragma: no cover

    async def _send_once(
        self,
        method: str,
        path: str,
        *,
        scope: str,
        expected: tuple[int, ...],
        json: dict[str, Any] | None,
    ) -> httpx.Response:
        token = await self._token_provider(audience=SOURCING_AUDIENCE, scope=scope)
        try:
            response = await self._http.request(
                method,
                f"{self._base_url}{path}",
                json=json,
                headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
            )
        except httpx.TransportError as exc:
            logger.warning("sourcing %s %s transport error: %s", method, path, type(exc).__name__)
            raise _Retryable(f"transport_error:{type(exc).__name__}") from None

        status = response.status_code
        if status in expected:
            return response
        code = _error_code(response)
        if status == 503 and code in _DISABLED_CODES:
            raise SourcingDisabled(code)
        if status in _RETRYABLE_STATUSES:
            logger.warning("sourcing %s %s answered %d %s", method, path, status, code)
            raise _Retryable(code)
        if status in (401, 403):
            raise SourcingAuthError(code)
        if status == 404:
            raise SourcingRunNotFound(code)
        if status == 409:
            raise SourcingConflict(code)
        if status in (400, 422):
            raise SourcingRequestRejected(code)
        raise SourcingProtocolError(f"unexpected status {status}")

    @staticmethod
    def _parse_run(response: httpx.Response) -> SourcingResearchRun:
        try:
            return SourcingResearchRun.model_validate(response.json())
        except (ValueError, ValidationError):
            raise SourcingProtocolError("response is not a research run") from None
