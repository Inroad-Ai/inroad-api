"""Client for inroad-intelligence, used only by the opportunity and ratings
sync jobs. Every request carries an A-03 bearer token. No retry
loop: the job runs every few minutes and resumes from its own state."""

from __future__ import annotations

from typing import Any
from urllib.parse import quote
from uuid import UUID

import httpx
from pydantic import ValidationError

from app.core.service_tokens import (
    ServiceTokenProvider,
    ServiceTokenSigner,
    ServiceTokensNotConfigured,
)
from app.core.settings import settings
from app.schemas.discover import DiscoverQueryResultsOut, FilterValue
from app.schemas.intelligence import (
    IntelligenceMatchPage,
    IntelligencePreferences,
    IntelligenceProfile,
    IntelligenceRatings,
)
from app.schemas.opportunities import OpportunitiesOut

INTELLIGENCE_AUDIENCE = "inroad-intelligence"
SCOPE_PROFILES_WRITE = "profiles:write"
SCOPE_MATCHES_READ = "matches:read"
SCOPE_FEEDBACK_WRITE = "feedback:write"
SCOPE_RATINGS_WRITE = "ratings:write"
SCOPE_PREFERENCES_READ = "preferences:read"
SCOPE_QUERIES_READ = "queries:read"


class IntelligenceError(Exception):
    """Messages carry intelligence's error code at most, never a body."""


class IntelligenceNotConfigured(IntelligenceError):
    pass


class IntelligenceRejected(IntelligenceError):
    """422: this one request is wrong, not the service; the others can go on."""


class IntelligenceMatchNotFound(IntelligenceError):
    """The match is gone there, e.g. the user opted out and back in."""


class IntelligenceClient:
    def __init__(
        self,
        base_url: str,
        token_provider: ServiceTokenProvider,
        *,
        http: httpx.AsyncClient | None = None,
        timeout_seconds: float = 10.0,
    ) -> None:
        if not base_url.startswith(("https://", "http://")):
            raise IntelligenceNotConfigured("intelligence base URL must be http(s)")
        self._base_url = base_url.rstrip("/")
        self._token_provider = token_provider
        # A bearer token never follows a
        # redirect or goes through an environment proxy.
        self._http = http or httpx.AsyncClient(
            timeout=timeout_seconds, follow_redirects=False, trust_env=False
        )

    @classmethod
    def from_settings(cls) -> IntelligenceClient:
        if not settings.intelligence_base_url:
            raise IntelligenceNotConfigured("INROAD_INTELLIGENCE_BASE_URL is not set")
        try:
            signer = ServiceTokenSigner.from_settings()
        except ServiceTokensNotConfigured as exc:
            raise IntelligenceNotConfigured(str(exc)) from None
        return cls(
            settings.intelligence_base_url,
            signer,
            timeout_seconds=settings.intelligence_timeout_seconds,
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    async def put_profile(self, user_id: UUID, profile: IntelligenceProfile) -> None:
        await self._send(
            "PUT",
            f"/v1/profiles/{user_id}",
            scope=SCOPE_PROFILES_WRITE,
            json=profile.model_dump(),
            expected=(204,),
        )

    async def delete_profile(self, user_id: UUID) -> None:
        await self._send(
            "DELETE", f"/v1/profiles/{user_id}", scope=SCOPE_PROFILES_WRITE, expected=(204,)
        )

    async def list_matches(self, *, cursor: str | None, limit: int) -> IntelligenceMatchPage:
        path = f"/v1/matches?limit={limit}"
        if cursor:
            path += f"&cursor={quote(cursor, safe='')}"
        response = await self._send("GET", path, scope=SCOPE_MATCHES_READ, expected=(200,))
        try:
            return IntelligenceMatchPage.model_validate(response.json())
        except (ValueError, ValidationError):
            raise IntelligenceError("response is not a match page") from None

    async def send_feedback(self, *, user_id: UUID, match_id: UUID, action: str) -> None:
        body = {"user_id": str(user_id), "match_id": str(match_id), "action": action}
        response = await self._send(
            "POST", "/v1/feedback", scope=SCOPE_FEEDBACK_WRITE, json=body, expected=(204, 404)
        )
        if response.status_code == 404:
            raise IntelligenceMatchNotFound("match_not_found")

    async def put_ratings(self, user_id: UUID, ratings: IntelligenceRatings) -> None:
        """Intelligence's copy becomes exactly these; an empty list clears it."""
        await self._send(
            "PUT",
            f"/v1/ratings/{user_id}",
            scope=SCOPE_RATINGS_WRITE,
            json=ratings.model_dump(mode="json"),
            expected=(204,),
        )

    async def get_preferences(self, user_id: UUID) -> IntelligencePreferences:
        response = await self._send(
            "GET", f"/v1/preferences/{user_id}", scope=SCOPE_PREFERENCES_READ, expected=(200,)
        )
        try:
            return IntelligencePreferences.model_validate(response.json())
        except (ValueError, ValidationError):
            raise IntelligenceError("response is not a preferences object") from None

    async def query_results(
        self,
        user_id: UUID,
        filters: dict[str, FilterValue],
        limit: int,
        profile: IntelligenceProfile | None = None,
    ) -> DiscoverQueryResultsOut:
        """A catalog card's filters, run for one user. The profile is the
        same snapshot the sync sends, and only for opted-in users."""
        payload: dict[str, Any] = {"user_id": str(user_id), "filters": filters, "limit": limit}
        if profile is not None:
            payload["profile"] = profile.model_dump()
        response = await self._send(
            "POST",
            "/v1/query-results",
            scope=SCOPE_QUERIES_READ,
            json=payload,
            expected=(200,),
        )
        try:
            return DiscoverQueryResultsOut.model_validate(response.json())
        except (ValueError, ValidationError):
            raise IntelligenceError("response is not query results") from None

    async def opportunities(
        self, user_id: UUID, limit: int, profile: IntelligenceProfile | None = None
    ) -> OpportunitiesOut:
        """Stored ATS postings ranked for one user, for the Opportunities
        page. The profile travels with the request: the page is open to
        everyone, while a snapshot stored there means opted into alerts."""
        payload: dict[str, Any] = {"user_id": str(user_id), "limit": limit}
        if profile is not None:
            payload["profile"] = profile.model_dump()
        response = await self._send(
            "POST",
            "/v1/opportunities",
            scope=SCOPE_MATCHES_READ,
            json=payload,
            expected=(200,),
        )
        try:
            return OpportunitiesOut.model_validate(response.json())
        except (ValueError, ValidationError):
            raise IntelligenceError("response is not opportunities") from None

    async def _send(
        self,
        method: str,
        path: str,
        *,
        scope: str,
        expected: tuple[int, ...],
        json: Any = None,
    ) -> httpx.Response:
        token = await self._token_provider(audience=INTELLIGENCE_AUDIENCE, scope=scope)
        try:
            response = await self._http.request(
                method,
                self._base_url + path,
                json=json,
                headers={"Authorization": f"Bearer {token}"},
            )
        except httpx.HTTPError as exc:
            raise IntelligenceError(f"request failed: {type(exc).__name__}") from None
        if response.status_code == 422 and 422 not in expected:
            raise IntelligenceRejected(f"{method} {path.split('?')[0]}: {_error_code(response)}")
        if response.status_code not in expected:
            raise IntelligenceError(f"{method} {path.split('?')[0]}: {_error_code(response)}")
        return response


def _error_code(response: httpx.Response) -> str:
    try:
        code = (response.json().get("error") or {}).get("code")
    except (ValueError, AttributeError):
        code = None
    return code if isinstance(code, str) and code else f"http_{response.status_code}"
