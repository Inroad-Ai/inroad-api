from __future__ import annotations

import re
from urllib.parse import urlsplit

import httpx

from app.core.llm.base import BaseLLMProvider
from app.schemas.onboarding import DraftRow, LinkReadOut
from app.services.onboarding.sources import github, personal_site, portfolio

_LOGIN = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$")


def _host(url: str) -> str:
    return (urlsplit(url).hostname or "").lower().removeprefix("www.")


async def read_link(
    url: str,
    *,
    github_http: httpx.AsyncClient,
    web_http: httpx.AsyncClient,
    site_provider: BaseLLMProvider | None = None,
    resume_provider: BaseLLMProvider | None = None,
) -> LinkReadOut:
    """Facts from a page the person pasted themselves. A GitHub profile is read through
    GitHub's API. A personal site is read with a few of its own pages, the profiles it
    links to and a resume file it offers. LinkedIn and the other social links are kept
    as links and never opened."""
    cleaned = url.strip()
    if not urlsplit(cleaned).scheme:
        cleaned = f"https://{cleaned}"
    parts = urlsplit(cleaned)
    host = _host(cleaned)
    if parts.scheme not in {"http", "https"} or "." not in host or personal_site.is_social(cleaned):
        return LinkReadOut(rows=[], name=None, about=None)

    resume = None
    if host == "github.com":
        login = parts.path.strip("/").split("/")[0]
        found = await github.read_login(github_http, login) if _LOGIN.match(login) else []
        about = next((row.value for row in found if row.key == "about"), None)
        name = next((row.value for row in found if row.key == "name"), None)
    else:
        site = await portfolio.read(
            cleaned,
            web_http=web_http,
            github_http=github_http,
            site_provider=site_provider,
            resume_provider=resume_provider,
        )
        found, about, name, resume = site.rows, site.about, site.name, site.resume

    # The person pointed us at this page themselves, so what it says about them is theirs.
    rows = [
        DraftRow(**row.model_dump(), basis="verified")
        for row in found
        if row.key not in {"about", "name"}
    ]
    return LinkReadOut(rows=rows, name=name, about=about, resume=resume)
