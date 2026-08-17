"""Tool: the company's LinkedIn page. Olostep is the only way in - LinkedIn
blocks plain HTTP outright. URL comes from the homepage fetch (a footer/nav
link); there is no search fallback here, a company that doesn't link its own
LinkedIn just doesn't get this source for the run."""

from __future__ import annotations

from app.schemas.dossier import LinkedInCompanyResult
from app.services.olostep_client import scrape


async def fetch_linkedin_company(url: str) -> LinkedInCompanyResult:
    markdown = await scrape(url)
    return LinkedInCompanyResult(url=url, raw_text=markdown)
