"""Discover chips built from a user's profile. Pure: no database or network.

Each chip is one search (a label and the filters intelligence understands).
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from app.schemas.discover import ChipOut, ChipsOut, DiscoverQueryOut, FilterValue
from app.services.match_fit import REGION_COUNTRIES

MAX_CHIPS = 20
MIN_COMPLETE = 3
STARTER_FLOOR = 6
MAX_ROLES = 4
MAX_SKILLS = 6
# Region chips offered to an Anywhere user, biggest data first.
EXPLORE_REGIONS = ("europe", "us", "uk", "middle_east", "canada", "uae")
EXPLORE_MAX = 4
EXPLORE_MAX_NO_SKILLS = 6
PROFILE_PREFIX = "p-"

REGION_LABELS = {
    "pakistan": "Pakistan",
    "middle_east": "the Middle East",
    "gulf_saudi": "Saudi Arabia and the Gulf",
    "uae": "the UAE",
    "europe": "Europe",
    "uk": "the UK",
    "us": "the US",
    "canada": "Canada",
}

# City to ISO country for the cities people most often type.
CITY_COUNTRY = {
    "london": "GB",
    "manchester": "GB",
    "edinburgh": "GB",
    "dublin": "IE",
    "berlin": "DE",
    "munich": "DE",
    "amsterdam": "NL",
    "paris": "FR",
    "madrid": "ES",
    "barcelona": "ES",
    "lisbon": "PT",
    "stockholm": "SE",
    "zurich": "CH",
    "dubai": "AE",
    "abu dhabi": "AE",
    "riyadh": "SA",
    "doha": "QA",
    "karachi": "PK",
    "lahore": "PK",
    "islamabad": "PK",
    "new york": "US",
    "san francisco": "US",
    "seattle": "US",
    "austin": "US",
    "boston": "US",
    "toronto": "CA",
    "vancouver": "CA",
    "singapore": "SG",
    "bangalore": "IN",
    "sydney": "AU",
}

_RANK = {"best": 0, "good": 1, "explore": 2}


@dataclass(frozen=True)
class ChipInput:
    target_roles: Sequence[str] = field(default_factory=list)
    skills: Sequence[str] = field(default_factory=list)
    location: str | None = None
    work_preference: Sequence[str] = field(default_factory=list)
    regions: Sequence[str] = field(default_factory=list)


def chip_input(profile: Any | None) -> ChipInput:
    """Reads the fields chips need from a profile row, or nothing for no profile."""
    if profile is None:
        return ChipInput()
    resume = profile.resume_parsed_json if isinstance(profile.resume_parsed_json, dict) else {}
    return ChipInput(
        target_roles=_clean(profile.target_roles),
        skills=_clean(resume.get("skills")),
        location=(profile.location or "").strip() or None,
        work_preference=list(profile.work_preference or []),
        regions=list(profile.regions or []),
    )


def _clean(values: Any, *, max_chars: int = 60) -> list[str]:
    if not isinstance(values, list | tuple):
        return []
    seen: set[str] = set()
    kept: list[str] = []
    for value in values:
        if not isinstance(value, str):
            continue
        text = " ".join(value.split())
        if 0 < len(text) <= max_chars and text.lower() not in seen:
            seen.add(text.lower())
            kept.append(text)
    return kept


def chip_slug(filters: dict[str, FilterValue]) -> str:
    digest = hashlib.sha1(json.dumps(filters, sort_keys=True).encode()).hexdigest()
    return f"{PROFILE_PREFIX}{digest[:12]}"


def _chip(
    label: str, filters: dict[str, FilterValue], kind: str, reason: str, relevance: str
) -> ChipOut:
    return ChipOut(
        slug=chip_slug(filters),
        label=label,
        category="profile",
        filters=filters,
        kind=kind,
        reason=reason,
        relevance=relevance,
    )


def _title(text: str) -> str:
    return text if any(c.isupper() for c in text) else text.title()


def _location_chip(location: str) -> ChipOut | None:
    city = location.split(",")[0].strip()
    if not city or len(city) > 60:
        return None
    filters: dict[str, FilterValue] = {"city": city.lower()}
    country = CITY_COUNTRY.get(city.lower())
    if country:
        filters["country"] = country
    return _chip(f"Jobs in {_title(city)}", filters, "location", "Your location", "best")


def _region_chip(region: str, *, relevance: str, reason: str) -> ChipOut | None:
    countries = REGION_COUNTRIES.get(region)
    if not countries:
        return None
    filters: dict[str, FilterValue] = {"country": sorted(countries)}
    return _chip(
        f"Opportunities in {REGION_LABELS.get(region, region)}",
        filters,
        "region",
        reason,
        relevance,
    )


def personalized_chips(data: ChipInput) -> list[ChipOut]:
    """Best first, then good, then explore. Capped at MAX_CHIPS, no repeats."""
    roles = _clean(data.target_roles)
    skills = _clean(data.skills)
    chips: list[ChipOut] = []
    for role in roles[:MAX_ROLES]:
        chips.append(
            _chip(
                f"{_title(role)} roles",
                {"role_keyword": role.lower()},
                "role",
                "Your target role",
                "best",
            )
        )
    if data.location and (loc := _location_chip(data.location)):
        chips.append(loc)
    if "remote" in data.work_preference:
        chips.append(
            _chip(
                "Remote-friendly companies",
                {"workplace": "remote"},
                "workplace",
                "Your work preference",
                "good",
            )
        )
    anywhere = "worldwide" in data.regions
    if not anywhere:
        for region in data.regions:
            if chip := _region_chip(region, relevance="good", reason="Your region"):
                chips.append(chip)
    for skill in skills[:MAX_SKILLS]:
        chips.append(
            _chip(
                f"{_title(skill)} opportunities",
                {"keywords": skill.lower()},
                "skill",
                "Your skill",
                "good",
            )
        )
    if anywhere:
        allowed = EXPLORE_MAX if (roles or skills) else EXPLORE_MAX_NO_SKILLS
        explore = [
            c
            for r in EXPLORE_REGIONS
            if (c := _region_chip(r, relevance="explore", reason="Worth exploring"))
        ]
        chips.extend(explore[:allowed])

    unique = {c.slug: c for c in chips}
    ordered = sorted(unique.values(), key=lambda c: _RANK[c.relevance])
    return ordered[:MAX_CHIPS]


def missing_fields(data: ChipInput) -> list[str]:
    missing = []
    if not _clean(data.target_roles):
        missing.append("target_roles")
    if not _clean(data.skills):
        missing.append("skills")
    if not data.location:
        missing.append("location")
    if not data.work_preference:
        missing.append("work_preference")
    if not data.regions:
        missing.append("regions")
    return missing


def starter_chips(catalog: Sequence[DiscoverQueryOut], *, need: int) -> list[ChipOut]:
    """Catalog cards that fill the page up, signal cards first."""
    ordered = sorted(catalog, key=lambda q: q.category != "signal")
    return [
        ChipOut(
            slug=q.slug,
            label=q.label,
            category=q.category,
            filters=q.filters,
            kind="starter",
            reason="Suggested to get you started",
            relevance="explore",
        )
        for q in ordered[: max(need, 0)]
    ]


def build_chips(data: ChipInput, catalog: Sequence[DiscoverQueryOut] = ()) -> ChipsOut:
    chips = personalized_chips(data)
    complete = len(chips) >= MIN_COMPLETE
    if not complete:
        chips = chips + starter_chips(catalog, need=STARTER_FLOOR - len(chips))
    return ChipsOut(chips=chips, complete=complete, missing_fields=missing_fields(data))
