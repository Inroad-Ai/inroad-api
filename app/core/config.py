"""Timeouts, env vars and constants. Nothing else reads os.environ directly."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

# Resolved from this file, not the working directory, so it loads the same
# whether uvicorn starts from inroad-api/ or the repo root. Must happen at
# import time: `settings` is built at the bottom of this module.
_ENV_FILE = Path(__file__).resolve().parents[2] / ".env"
load_dotenv(_ENV_FILE, override=False)


def _float_env(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return float(raw)
    except ValueError:
        return default


_ORIGIN = re.compile(r"https?://[^/\s,*]+")


def _origins_env(name: str, default: str) -> tuple[str, ...]:
    # Browsers never send a trailing slash, and a bad entry would never match, so fail at startup.
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        raw = default
    origins = tuple(dict.fromkeys(o.strip().rstrip("/") for o in raw.split(",") if o.strip()))
    for origin in origins:
        if not _ORIGIN.fullmatch(origin):
            raise ValueError(f"{name}: '{origin}' is not an origin like https://app.example.com")
    return origins or (default,)


# A match run never lists more companies than this, whatever the env says.
MAX_MATCHED_COMPANIES = 10
# A first scan researches this many in full; a handful done properly beats ten half-filled.
DEFAULT_MATCHED_COMPANIES = 3


def _int_env(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return int(raw)
    except ValueError:
        return default


# Not frozen: every module holds a reference to this one instance, and
# mutating a field is how a test override reaches them.
@dataclass
class Settings:
    # Per-lookup budget: the three run concurrently, so a dossier costs
    # roughly one of these, not three.
    service_timeout: float
    # Backstop for the whole request, in case something escapes the above.
    total_timeout: float
    # Much shorter, so an unroutable host fails fast instead of eating a slot.
    connect_timeout: float

    user_agent: str
    max_news_items: int
    max_homepage_bytes: int
    # Capped excerpt of homepage body text handed to the synthesis LLM call.
    # Not the whole page: it's context for a prompt, not a document to keep.
    max_body_text_chars: int
    news_rss_template: str
    hn_search_api: str
    gdelt_search_api: str
    greenhouse_api: str
    lever_api: str
    ashby_api: str
    log_level: str

    cache_ttl_seconds: float
    history_limit: int
    allowed_origins: tuple[str, ...]

    olostep_api_key: str
    olostep_base_url: str
    # Separate, longer tier from service_timeout: Olostep is a remote
    # rendering service, not a raw socket, and runs noticeably slower than
    # the plain-HTTP tools.
    olostep_timeout: float
    # careers-roles is a scrape *and then* an LLM extraction call, not one
    # network hop like LinkedIn or hiring's probes, so it needs more room
    # than olostep_timeout gives everything else - was the most common
    # source of a false "timed out" on an otherwise fully successful run.
    careers_roles_timeout: float
    # Higher still than careers_roles_timeout: when the team-page tier comes
    # up thin, the LinkedIn-search fallback chains a search call, several
    # concurrent profile scrapes, and one more LLM call after that.
    people_timeout: float

    apollo_base_url: str
    # Short on purpose, unlike the LLM-backed timeouts above: this is one or
    # two plain REST calls per missing-email person (the waterfall tries a
    # second connector only if the first one fails), run concurrently
    # across people, not chained with a scrape or an extraction call.
    contact_enrichment_timeout: float
    # Each lookup spends the user's own Apollo/Hunter credits, so one research
    # looks up at most this many people, and a person a provider had nothing
    # for is not asked again until the miss expires.
    contact_enrichment_batch_max: int
    contact_enrichment_miss_ttl_seconds: float

    # How many of the profile's target_roles feed build_search_queries, and
    # how many companies one match run saves. Bounded so a profile with a
    # long target_roles list can't balloon a single run's Olostep/LLM cost.
    match_max_target_roles: int
    match_default_company_count: int
    # Raw hits collected across all search queries before extraction runs -
    # a second bound independent of role count, since one query can return
    # many hits on its own.
    match_max_search_hits: int

    @classmethod
    def from_env(cls) -> Settings:
        return cls(
            service_timeout=_float_env("SERVICE_TIMEOUT", 5.0),
            # Raised from 12.0: hiring now also runs Olostep probes under
            # OLOSTEP_TIMEOUT_SECONDS (15s default), and this has to stay
            # comfortably above that or it cuts them off before they finish.
            total_timeout=_float_env("TOTAL_TIMEOUT", 20.0),
            connect_timeout=_float_env("CONNECT_TIMEOUT", 3.0),
            user_agent=os.getenv(
                "USER_AGENT",
                "inroad-api/1.0 (+https://github.com/; research bot)",
            ),
            max_news_items=_int_env("MAX_NEWS_ITEMS", 6),
            max_homepage_bytes=_int_env("MAX_HOMEPAGE_BYTES", 2_000_000),
            max_body_text_chars=_int_env("MAX_BODY_TEXT_CHARS", 3000),
            news_rss_template=os.getenv(
                "NEWS_RSS_TEMPLATE",
                "https://news.google.com/rss/search?q={query}&hl=en-US&gl=US&ceid=US:en",
            ),
            hn_search_api=os.getenv(
                "HN_SEARCH_API", "https://hn.algolia.com/api/v1/search_by_date"
            ),
            gdelt_search_api=os.getenv(
                "GDELT_SEARCH_API", "https://api.gdeltproject.org/api/v2/doc/doc"
            ),
            greenhouse_api=os.getenv(
                "GREENHOUSE_API",
                "https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true",
            ),
            lever_api=os.getenv("LEVER_API", "https://api.lever.co/v0/postings/{slug}?mode=json"),
            ashby_api=os.getenv(
                "ASHBY_API", "https://api.ashbyhq.com/posting-api/job-board/{slug}"
            ),
            log_level=os.getenv("LOG_LEVEL", "INFO"),
            cache_ttl_seconds=_float_env("CACHE_TTL_SECONDS", 3600.0),
            history_limit=_int_env("HISTORY_LIMIT", 20),
            allowed_origins=_origins_env("ALLOWED_ORIGIN", "http://localhost:3000"),
            olostep_api_key=os.getenv("OLOSTEP_API_KEY", ""),
            olostep_base_url=os.getenv("OLOSTEP_BASE_URL", "https://api.olostep.com/v1"),
            olostep_timeout=_float_env("OLOSTEP_TIMEOUT_SECONDS", 15.0),
            careers_roles_timeout=_float_env("CAREERS_ROLES_TIMEOUT_SECONDS", 25.0),
            people_timeout=_float_env("PEOPLE_TIMEOUT_SECONDS", 35.0),
            apollo_base_url=os.getenv("APOLLO_BASE_URL", "https://api.apollo.io/api/v1"),
            contact_enrichment_timeout=_float_env("CONTACT_ENRICHMENT_TIMEOUT_SECONDS", 15.0),
            contact_enrichment_batch_max=max(0, _int_env("CONTACT_ENRICHMENT_BATCH_MAX", 8)),
            contact_enrichment_miss_ttl_seconds=_float_env(
                "CONTACT_ENRICHMENT_MISS_TTL_SECONDS", 7 * 24 * 3600.0
            ),
            match_max_target_roles=_int_env("MATCH_MAX_TARGET_ROLES", 5),
            match_default_company_count=max(
                1,
                min(
                    _int_env("MATCH_DEFAULT_COMPANY_COUNT", DEFAULT_MATCHED_COMPANIES),
                    MAX_MATCHED_COMPANIES,
                ),
            ),
            match_max_search_hits=_int_env("MATCH_MAX_SEARCH_HITS", 20),
        )


settings = Settings.from_env()

# Tried on the company's own domain when no ATS board is found.
CAREERS_PATHS = ("/careers", "/jobs", "/careers/", "/about/careers", "/company/careers")

# Tried on the company's own domain to find named people (founders, execs,
# HR, recruiters) worth including in the dossier.
TEAM_PATHS = (
    "/about",
    "/about-us",
    "/team",
    "/our-team",
    "/leadership",
    "/company/team",
    "/people",
)

# Weak but serviceable signal that a careers page is actually listing roles.
HIRING_KEYWORDS = (
    "open position",
    "open role",
    "job opening",
    "we're hiring",
    "we are hiring",
    "join our team",
    "view all jobs",
    "apply now",
    "current openings",
)
