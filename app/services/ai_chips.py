"""AI-written Discover chips. The model reads the profile and suggests searches
that combine signals. Results are cached per profile state (Redis, with an
in-process fallback). Any failure returns None so callers use the plain chips."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from typing import Literal

from pydantic import BaseModel, ValidationError
from redis.exceptions import RedisError

from app.core.arq_pool import get_arq_pool
from app.core.llm.provider import get_llm_provider
from app.core.settings import settings
from app.db.cache import TTLCache
from app.schemas.discover import ChipOut, FilterValue
from app.services.profile_chips import MAX_CHIPS, ChipInput, chip_slug

logger = logging.getLogger(__name__)

_KEY_PREFIX = "inroad:ai-chips"
CHIP_COUNT = 8
ALLOWED_KEYS = frozenset({"role_keyword", "keywords", "city", "country", "workplace"})
MAX_FILTERS = 3
_VALUE_MAX = 60

LABEL_MAX = 36
REASON_MAX = 60

_local = TTLCache(ttl_seconds=settings.ai_chips_cache_ttl_seconds)

PROMPT = """You are helping a job seeker find companies to apply to. Given their \
profile, generate {count} search suggestions. Each suggestion should feel like a \
specific, actionable search idea, not a generic category.

Combine multiple signals when it makes the search more targeted. For example, \
combine a skill with a location, or a role with a work mode.

User profile:
- Target roles: {roles}
- Skills: {skills}
- Location: {location}
- Work preference: {work_preference}
- Regions: {regions}

Each suggestion must use filters from this set:
- role_keyword (str): a job title or role, lowercase
- keywords (str): a skill or technology name, lowercase
- city (str): a city name, lowercase
- country (str or list of str): ISO 2-letter country codes
- workplace (str): "remote"

Rules:
- Use 1 to 3 filters per suggestion. More filters means more specific.
- The first 2-3 suggestions are the strongest matches (relevance: "best"). The \
next 2-3 are good alternatives (relevance: "good"). The last 1-2 can be \
exploratory (relevance: "explore").
- Labels are short: 2 to 5 words, 32 characters at most, like "Spring Boot, remote" \
or "Node + React, anywhere". No filler words such as "roles", "jobs" or "positions".
- Reasons are one short phrase of 8 words at most, like "Matches your Spring Boot work". \
Do not repeat the label or write "best match" or "explore".
- Do not repeat the same filter combination twice.
- Generate exactly {count} suggestions."""


class AiChipSuggestion(BaseModel):
    label: str
    filters: dict[str, str | list[str]]
    reason: str
    relevance: Literal["best", "good", "explore"]


class AiChipsResult(BaseModel):
    chips: list[AiChipSuggestion]


def _cache_key(data: ChipInput) -> str:
    payload = json.dumps(
        {
            "roles": list(data.target_roles),
            "skills": list(data.skills),
            "location": data.location,
            "work": list(data.work_preference),
            "regions": list(data.regions),
        },
        sort_keys=True,
    )
    return f"{_KEY_PREFIX}:{hashlib.sha256(payload.encode()).hexdigest()[:24]}"


def _has_signal(data: ChipInput) -> bool:
    return bool(data.target_roles or data.skills or data.location or data.regions)


def _join(values: object) -> str:
    items = list(values) if isinstance(values, list | tuple) else []
    return ", ".join(str(v) for v in items) or "none"


def _build_prompt(data: ChipInput) -> str:
    return PROMPT.format(
        count=CHIP_COUNT,
        roles=_join(data.target_roles),
        skills=_join(data.skills),
        location=data.location or "none",
        work_preference=_join(data.work_preference),
        regions=_join(data.regions),
    )


def _clean_filters(raw: dict[str, str | list[str]]) -> dict[str, FilterValue] | None:
    """Only known keys with short, non-empty values. None if nothing is left."""
    out: dict[str, FilterValue] = {}
    for key, value in raw.items():
        if key not in ALLOWED_KEYS:
            continue
        if isinstance(value, list):
            items = [v.strip().lower() for v in value if isinstance(v, str) and v.strip()]
            items = [v for v in items if len(v) <= _VALUE_MAX]
            cleaned: FilterValue = items
            if not items:
                continue
        else:
            text = value.strip().lower()
            if not text or len(text) > _VALUE_MAX:
                continue
            cleaned = text
        if key == "country":
            codes = cleaned if isinstance(cleaned, list) else [cleaned]
            if any(len(c) != 2 or not c.isalpha() for c in codes):
                continue
            cleaned = [c.upper() for c in codes]
        elif key == "workplace":
            if cleaned != "remote":
                continue
        elif isinstance(cleaned, list):
            cleaned = cleaned[0]
        out[key] = cleaned
        if len(out) == MAX_FILTERS:
            break
    return out or None


def _shorten(text: str, limit: int) -> str:
    """Whitespace-collapsed text cut at a word boundary, with an ellipsis."""
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    cut = text[: limit - 1].rsplit(" ", 1)[0].rstrip(" ,;:-+") or text[: limit - 1]
    return f"{cut}…"


def _to_chips(result: AiChipsResult) -> list[ChipOut]:
    chips: list[ChipOut] = []
    seen: set[str] = set()
    for item in result.chips:
        filters = _clean_filters(item.filters)
        label = _shorten(item.label, LABEL_MAX)
        if filters is None or not label:
            continue
        slug = chip_slug(filters)
        if slug in seen:
            continue
        seen.add(slug)
        chips.append(
            ChipOut(
                slug=slug,
                label=label,
                category="profile",
                filters=filters,
                kind="ai",
                reason=_shorten(item.reason, REASON_MAX),
                relevance=item.relevance,
            )
        )
    return chips[:MAX_CHIPS]


async def generate_ai_chips(data: ChipInput) -> list[ChipOut]:
    provider = get_llm_provider()
    result = await asyncio.wait_for(
        provider.generate_structured(_build_prompt(data), AiChipsResult),
        timeout=settings.ai_chips_timeout_seconds,
    )
    return _to_chips(result)


async def _read(key: str) -> list[ChipOut] | None:
    local = _local.get(key)
    if local is not None:
        return local
    try:
        raw = await get_arq_pool().get(key)
    except (RuntimeError, RedisError, OSError):
        return None
    if not raw:
        return None
    try:
        chips = [ChipOut.model_validate(item) for item in json.loads(raw)]
    except (ValueError, ValidationError, TypeError):
        return None
    _local.set(key, chips)
    return chips


async def _write(key: str, chips: list[ChipOut]) -> None:
    _local.set(key, chips)
    try:
        ttl = max(1, int(settings.ai_chips_cache_ttl_seconds))
        await get_arq_pool().set(key, json.dumps([c.model_dump() for c in chips]), ex=ttl)
    except (RuntimeError, RedisError, OSError) as exc:
        logger.warning("ai chips not stored in redis: %s", type(exc).__name__)


async def get_or_generate(data: ChipInput) -> list[ChipOut] | None:
    """Cached chips, or fresh ones from the model. None on any failure."""
    if not _has_signal(data):
        return None
    key = _cache_key(data)
    cached = await _read(key)
    if cached:
        return cached
    try:
        chips = await generate_ai_chips(data)
    except Exception as exc:  # any failure falls back to the plain chips
        logger.warning(
            "ai chips unavailable", extra={"extra_fields": {"error": type(exc).__name__}}
        )
        return None
    if not chips:
        return None
    await _write(key, chips)
    return chips


async def cached_filters(data: ChipInput, slug: str) -> dict[str, FilterValue] | None:
    """Filters of a cached AI chip, or None (expired, evicted or never made)."""
    chips = await _read(_cache_key(data))
    for chip in chips or []:
        if chip.slug == slug:
            return chip.filters
    return None
