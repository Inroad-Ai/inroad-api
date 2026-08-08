"""Small pure helpers for turning user input into something fetchable."""

from __future__ import annotations

import re
from urllib.parse import urlsplit

_STRIP_PREFIX = re.compile(r"^(https?://)?(www\.)?", re.IGNORECASE)
_VALID = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$")


def normalize_domain(raw: str) -> str:
    """'https://WWW.Stripe.com/pricing?x=1' -> 'stripe.com'."""
    candidate = (raw or "").strip().lower()
    if "://" in candidate:
        candidate = urlsplit(candidate).netloc or candidate
    candidate = _STRIP_PREFIX.sub("", candidate)
    candidate = candidate.split("/")[0].split("?")[0].split("#")[0]
    return candidate.rstrip(".")


def is_valid_domain(domain: str) -> bool:
    return bool(domain) and len(domain) <= 253 and bool(_VALID.match(domain))


def homepage_url(domain: str) -> str:
    return f"https://{domain}/"


def company_slug(domain: str) -> str:
    """'boards.greenhouse.io' style slug guess: 'acme.co.uk' -> 'acme'."""
    return normalize_domain(domain).split(".")[0]


def company_name(domain: str) -> str:
    """Human-ish name used as the news search query."""
    return company_slug(domain).replace("-", " ").title()
