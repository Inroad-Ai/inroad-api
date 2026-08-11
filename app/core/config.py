"""Timeouts, env vars and constants.

Everything tunable lives here so no service module reads os.environ directly.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

# inroad-api/.env, resolved from this file rather than the working directory,
# so it loads the same whether uvicorn is started from inroad-api/ or the repo
# root. This has to run here, at import time, and not in main.py: `settings` is
# built at the bottom of this module, so by the time anything else imports it
# the values are already fixed. Real environment variables win (override=False)
# - a deployed environment that sets these for real is unaffected by a stray
# .env sitting next to the code.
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


# Deliberately not frozen: tests override a single field with
# monkeypatch.setattr (shrinking service_timeout to 0.2s, for instance) and
# every module holds a reference to this same instance, so mutation is how the
# override reaches them.
@dataclass
class Settings:
    # Per-service budget. This is the number that matters: each of the three
    # lookups gets its own asyncio.timeout() of this length, so the whole
    # dossier costs roughly one of these, not three.
    service_timeout: float

    # Ceiling on the entire request, a backstop in case something escapes the
    # per-service budget (a sync call blocking the loop, for instance).
    total_timeout: float

    # httpx-level connect timeout, deliberately much shorter than the service
    # budget so an unroutable host fails fast instead of eating the whole slot.
    connect_timeout: float

    user_agent: str
    max_news_items: int
    max_homepage_bytes: int
    news_rss_template: str
    greenhouse_api: str
    lever_api: str
    log_level: str

    # How long a completed dossier stays servable without refetching.
    cache_ttl_seconds: float

    # Hard cap on the in-memory run log, so a long-running process can't grow
    # without bound.
    history_limit: int

    # Origin allowed through CORS, i.e. where the Next.js frontend runs.
    allowed_origin: str

    # Same Supabase project the frontend points at (NEXT_PUBLIC_SUPABASE_URL /
    # NEXT_PUBLIC_SUPABASE_ANON_KEY). The anon key is safe to hold here, same
    # as it's safe in the browser bundle - RLS does the real access control.
    supabase_url: str
    supabase_anon_key: str
    # Supabase issues tokens with this fixed audience for authenticated users.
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

# Paths tried on the company's own domain when no ATS board is found.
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
