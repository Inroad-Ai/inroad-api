"""Timeouts, env vars and constants. Nothing else reads os.environ directly."""

from __future__ import annotations

import os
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
    news_rss_template: str
    greenhouse_api: str
    lever_api: str
    log_level: str

    cache_ttl_seconds: float
    history_limit: int
    allowed_origin: str

    # Same project the frontend points at. The anon key is safe here for the
    # same reason it is safe in the browser bundle: RLS does the access control.
    supabase_url: str
    supabase_anon_key: str
    supabase_jwt_audience: str

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            service_timeout=_float_env("SERVICE_TIMEOUT", 5.0),
            total_timeout=_float_env("TOTAL_TIMEOUT", 12.0),
            connect_timeout=_float_env("CONNECT_TIMEOUT", 3.0),
            user_agent=os.getenv(
                "USER_AGENT",
                "inroad-api/1.0 (+https://github.com/; research bot)",
            ),
            max_news_items=_int_env("MAX_NEWS_ITEMS", 6),
            max_homepage_bytes=_int_env("MAX_HOMEPAGE_BYTES", 2_000_000),
            news_rss_template=os.getenv(
                "NEWS_RSS_TEMPLATE",
                "https://news.google.com/rss/search?q={query}&hl=en-US&gl=US&ceid=US:en",
            ),
            greenhouse_api=os.getenv(
                "GREENHOUSE_API",
                "https://boards-api.greenhouse.io/v1/boards/{slug}/jobs",
            ),
            lever_api=os.getenv(
                "LEVER_API", "https://api.lever.co/v0/postings/{slug}?mode=json"
            ),
            log_level=os.getenv("LOG_LEVEL", "INFO"),
            cache_ttl_seconds=_float_env("CACHE_TTL_SECONDS", 3600.0),
            history_limit=_int_env("HISTORY_LIMIT", 20),
            allowed_origin=os.getenv("ALLOWED_ORIGIN", "http://localhost:3000"),
            supabase_url=os.getenv("SUPABASE_URL", ""),
            supabase_anon_key=os.getenv("SUPABASE_ANON_KEY", ""),
            supabase_jwt_audience=os.getenv("SUPABASE_JWT_AUDIENCE", "authenticated"),
        )


settings = Settings.from_env()

# Tried on the company's own domain when no ATS board is found.
CAREERS_PATHS = ("/careers", "/jobs", "/careers/", "/about/careers", "/company/careers")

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
