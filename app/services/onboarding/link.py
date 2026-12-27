from __future__ import annotations

import re
from urllib.parse import urlsplit

import httpx

from app.schemas.onboarding import DraftRow, LinkReadOut
from app.services.onboarding.sources import github, personal_site

_LOGIN = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$")


def _host(url: str) -> str:
    return (urlsplit(url).hostname or "").lower().removeprefix("www.")


async def read_link(
    url: str, *, github_http: httpx.AsyncClient, web_http: httpx.AsyncClient
) -> LinkReadOut:
    """Facts from a page the person pasted themselves. A GitHub profile is read through
    GitHub's API and a personal site for its own description. LinkedIn and the other
    social links are kept as links and never opened."""
    cleaned = url.strip()
    if not urlsplit(cleaned).scheme:
        cleaned = f"https://{cleaned}"
    parts = urlsplit(cleaned)
    host = _host(cleaned)
    if parts.scheme not in {"http", "https"} or "." not in host or personal_site.is_social(cleaned):
        return LinkReadOut(rows=[], name=None, about=None)

    if host == "github.com":
        login = parts.path.strip("/").split("/")[0]
        found = await github.read_login(github_http, login) if _LOGIN.match(login) else []
    else:
        found = await personal_site.read(web_http, cleaned)

    about = next((row.value for row in found if row.key == "about"), None)
    name = next((row.value for row in found if row.key == "name"), None)
    # The person pointed us at this page themselves, so what it says about them is theirs.
    rows = [
        DraftRow(**row.model_dump(), basis="verified")
        for row in found
        if row.key not in {"about", "name"}
    ]
    return LinkReadOut(rows=rows, name=name, about=about)
