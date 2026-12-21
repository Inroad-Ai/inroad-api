"""Live search for one Discover chip: the slow company discovery (the open web
and company ATS boards) that runs after the instant results. The job writes its
state to Redis; the page polls it. The state names its owner, so a run id alone
reads nothing."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from pydantic import ValidationError

from app.core.errors import AppError
from app.schemas.discover import DiscoverResultItem, FilterValue, LiveSearchOut
from app.schemas.intelligence import IntelligenceProfile
from app.schemas.sourcing import SourcingDiscoveredCompany, SourcingDiscoveryRequest
from app.services import match_discovery
from app.services.discover_queries import SourcingClient, SourcingError, as_list, score_items
from app.utils.countries import country_name

logger = logging.getLogger(__name__)

JOB_NAME = "chip_live_search_job"
STATE_TTL_SECONDS = 3600
MAX_CANDIDATES = 15
MAX_ROLES = 4


def state_key(run_id: UUID | str) -> str:
    return f"inroad:chip-live:{run_id}"


def discovery_request(
    run_id: UUID, filters: dict[str, FilterValue]
) -> SourcingDiscoveryRequest | None:
    """The chip as a discovery request, or None when it names no role or keyword."""
    keywords = match_discovery.generic(as_list(filters.get("keywords")), limit=6, max_chars=40)
    roles = match_discovery.generic(
        as_list(filters.get("role_keyword")), limit=MAX_ROLES, max_chars=80
    )
    roles = roles or keywords[:MAX_ROLES]
    if not roles:
        return None
    city = as_list(filters.get("city"))[:1]
    country = [
        (country_name(c) or c) if len(c) == 2 else c for c in as_list(filters.get("country"))[:1]
    ]
    return SourcingDiscoveryRequest(
        request_id=f"chips:{run_id}",
        roles=roles,
        keywords=keywords,
        locations=match_discovery.generic(city + country, limit=2, max_chars=60),
        remote=filters.get("workplace") == "remote",
        max_candidates=MAX_CANDIDATES,
    )


def to_item(company: SourcingDiscoveredCompany) -> DiscoverResultItem | None:
    posting = company.posting
    if posting is None:
        return None
    return DiscoverResultItem(
        domain=company.domain,
        signal_id=uuid5(NAMESPACE_URL, posting.url),
        signal_type="job_posting",
        title=posting.title,
        url=posting.url,
        excerpt=(posting.description or "")[:200] or None,
        score=0.0,
        reasons=[],
        signal_count=1,
        posting_city=posting.city,
        posting_country=posting.country,
        workplace_type=posting.workplace_type,
        posting_date=posting.posted_at.date() if posting.posted_at else None,
    )


async def write(redis: Any, run_id: UUID, user_id: UUID, status: str, items: list[Any]) -> None:
    payload = {"user_id": str(user_id), "status": status, "items": items}
    await redis.set(state_key(run_id), json.dumps(payload), ex=STATE_TTL_SECONDS)


async def start(redis: Any, user_id: UUID, filters: dict[str, FilterValue]) -> UUID:
    run_id = uuid4()
    await write(redis, run_id, user_id, "searching", [])
    job = await redis.enqueue_job(
        JOB_NAME, str(user_id), str(run_id), filters, _job_id=f"chip-live:{run_id}"
    )
    if job is None:
        raise AppError("live_search_unavailable", "Live search could not start.", status_code=503)
    return run_id


async def read(redis: Any, user_id: UUID, run_id: UUID) -> LiveSearchOut:
    raw = await redis.get(state_key(run_id))
    if not raw:
        return LiveSearchOut(status="not_found")
    try:
        data = json.loads(raw)
        if data["user_id"] != str(user_id):
            return LiveSearchOut(status="not_found")
        return LiveSearchOut.model_validate({"status": data["status"], "items": data["items"]})
    except (ValueError, KeyError, TypeError, ValidationError):
        return LiveSearchOut(status="not_found")


async def run(
    redis: Any,
    *,
    user_id: UUID,
    run_id: UUID,
    filters: dict[str, FilterValue],
    profile: IntelligenceProfile | None,
    sourcing_factory: Callable[[], SourcingClient] = SourcingClient.from_settings,
) -> None:
    request = discovery_request(run_id, filters)
    if request is None:
        await write(redis, run_id, user_id, "done", [])
        return
    try:
        client = sourcing_factory()
        try:
            found = await match_discovery.discover(client, request)
        finally:
            await client.aclose()
    except (SourcingError, match_discovery.DiscoveryFailed, AppError) as exc:
        logger.warning(
            "chip live search failed", extra={"extra_fields": {"error": type(exc).__name__}}
        )
        await write(redis, run_id, user_id, "failed", [])
        return
    items = [i for c in found.candidates if (i := to_item(c)) is not None]
    if profile is not None:
        score_items(items, profile)
        items.sort(key=lambda i: i.score, reverse=True)
    await write(redis, run_id, user_id, "done", [i.model_dump(mode="json") for i in items])
