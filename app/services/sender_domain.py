"""Whether the user's sending domain is set up so mail filters trust it:
SPF that includes Google, a DMARC policy, and a Google DKIM key. Read from
Google's public DNS-over-HTTPS once, no retry. A Gmail address is managed by
Google and needs none of it."""

from __future__ import annotations

import logging
from typing import Literal

import httpx

from app.utils.http_client import get_client

logger = logging.getLogger(__name__)

DNS_URL = "https://dns.google/resolve"
TIMEOUT_SECONDS = 5.0
GOOGLE_MANAGED = frozenset({"gmail.com", "googlemail.com"})
Check = Literal["ok", "missing", "unknown"]

_SENTENCES = {
    "spf": {
        "ok": "SPF lets Google send for your domain.",
        "missing": "Add an SPF record that includes _spf.google.com.",
        "unknown": "SPF could not be checked right now.",
    },
    "dmarc": {
        "ok": "DMARC is set.",
        "missing": "Add a DMARC record at _dmarc.{domain}.",
        "unknown": "DMARC could not be checked right now.",
    },
    "dkim": {
        "ok": "Google's DKIM key is published.",
        "missing": "Turn on DKIM signing in Google Workspace and publish its key.",
        "unknown": "DKIM could not be checked right now.",
    },
}


async def _txt(name: str) -> list[str] | None:
    """The TXT records at `name`, or None when DNS could not be read."""
    try:
        response = await get_client().get(
            DNS_URL, params={"name": name, "type": "TXT"}, timeout=TIMEOUT_SECONDS
        )
        response.raise_for_status()
        answers = response.json().get("Answer") or []
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning("sender domain dns lookup failed: %s", type(exc).__name__)
        return None
    return [
        str(a.get("data", "")).replace('" "', "").strip('"') for a in answers if a.get("type") == 16
    ]


def _status(records: list[str] | None, ok: bool) -> Check:
    if records is None:
        return "unknown"
    return "ok" if ok else "missing"


async def check(address: str) -> dict[str, object]:
    domain = address.rpartition("@")[2].strip().lower()
    if domain in GOOGLE_MANAGED:
        return {
            "domain": domain,
            "managed_by_google": True,
            "checks": {},
            "message": "Gmail addresses are set up by Google. Nothing to do.",
        }
    spf = await _txt(domain)
    dmarc = await _txt(f"_dmarc.{domain}")
    dkim = await _txt(f"google._domainkey.{domain}")
    found = {
        "spf": _status(
            spf, any(r.startswith("v=spf1") and "include:_spf.google.com" in r for r in spf or [])
        ),
        "dmarc": _status(dmarc, any(r.startswith("v=DMARC1") for r in dmarc or [])),
        "dkim": _status(dkim, bool(dkim)),
    }
    checks = {
        name: {"status": value, "message": _SENTENCES[name][value].format(domain=domain)}
        for name, value in found.items()
    }
    all_ok = all(value == "ok" for value in found.values())
    return {
        "domain": domain,
        "managed_by_google": False,
        "checks": checks,
        "message": "Your domain is set up for sending."
        if all_ok
        else "Fix the items marked missing so your emails reach inboxes.",
    }
