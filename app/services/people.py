"""Tool: named people at the company - founders, execs, HR, recruiters,
employees - and any public email or LinkedIn profile a source actually
published next to their name.

Two tiers. Tier 1 is the company's own team/about page: same "scrape then
LLM-extract" shape as the careers page (see sources/careers_page.py), and
the only tier that can ever surface an email, since a company's own team
page is the only source here that plausibly prints one. Tier 2 only runs
when Tier 1 comes up thin - a couple of targeted LinkedIn searches (same
olostep_client.search() call hiring.py already uses for presence checks),
each candidate profile scraped and extracted in one combined LLM call
rather than one call per profile.
"""

from __future__ import annotations

import asyncio

import httpx
from pydantic import BaseModel, Field

from app.core.config import TEAM_PATHS
from app.core.llm.base import BaseLLMProvider
from app.schemas.dossier import HomepageResult, PeopleResult, Person, PersonRole
from app.services.olostep_client import scrape, search
from app.utils.domain import company_name

# A company with a genuinely large team page should show more than a
# handful of people, capped only so the dossier doesn't balloon.
_MAX_EXTRACTED_PEOPLE = 25
_MAX_PAGE_CHARS_FOR_EXTRACTION = 8000

# Tier 2 only fires when Tier 1 found fewer people than this.
_TIER2_TRIGGER_THRESHOLD = 2
_MAX_LINKEDIN_PROFILES = 4
_LINKEDIN_SEARCH_QUERIES = (
    "{name} founder OR co-founder site:linkedin.com/in",
    '{name} HR OR recruiter OR "talent acquisition" site:linkedin.com/in',
)

_TEAM_PAGE_EXTRACTION_PROMPT = (
    "The text below is a company's team/about/leadership page. List every "
    "named person who actually appears on it, with:\n"
    "- name: their full name, exactly as written\n"
    "- role_category: one of founder, co_founder, executive, hr, recruiter, "
    "employee - the closest match to their stated title (CEO/CTO/VP/Head of "
    "X is executive; Talent Acquisition/People Ops is recruiter; HR/People "
    "team is hr; no clear title or an individual-contributor role is "
    "employee)\n"
    "- title: their job title as stated, translated to English if the page "
    "isn't in English, or omitted if none is given\n"
    "- email: only if an email address is written directly next to their "
    "name on the page - never guess or construct one\n"
    "- linkedin_url: only if a linkedin.com/in/ link is directly associated "
    "with their name on the page\n"
    "Do not invent a person who isn't named. Skip generic team blurbs with "
    "no name attached. Return an empty list if no one is named.\n\n{page}"
)

_LINKEDIN_PROFILE_EXTRACTION_PROMPT = (
    "The company being researched is: {company_context}\n\n"
    "Below are one or more scraped LinkedIn profile pages, each preceded by "
    "the URL it was scraped from. A generic company name search can return "
    "someone at a completely different company that happens to share the "
    "same or a similar name - check each profile's current "
    "employer/headline against the company described above before "
    "extracting anything. If a profile is clearly for a different company "
    "(different product, different industry, different description), skip "
    "it entirely - do not extract that person, even if their title or role "
    "looks like a good match. When genuinely unsure whether it's the same "
    "company, skip it rather than guess.\n\n"
    "For each block that clearly shows one named person's profile at the "
    "company described above, extract:\n"
    "- name: their full name as shown\n"
    "- role_category: one of founder, co_founder, executive, hr, recruiter, "
    "employee - the closest match to their current headline/title\n"
    "- title: their current title/headline as shown, or omitted if unclear\n"
    "- linkedin_url: the exact URL that block was scraped from\n"
    "Never fill in email - a public LinkedIn profile page does not show "
    "one, so it must always be omitted here, never guessed. Skip a block "
    "that isn't a real profile (a login wall, a blocked/error page). Return "
    "an empty list if nothing usable is found.\n\n{profiles}"
)


class _ExtractedPerson(BaseModel):
    name: str
    role_category: PersonRole
    title: str | None = None
    linkedin_url: str | None = None
    email: str | None = None


class _ExtractedPeople(BaseModel):
    people: list[_ExtractedPerson] = Field(default_factory=list)


async def find_team_page_url(domain: str, client: httpx.AsyncClient) -> str | None:
    """First team/about page that answers 200. Same "found it, didn't
    verify deeply" rigor as careers_page.scan."""
    for path in TEAM_PATHS:
        try:
            response = await client.get(f"https://{domain}{path}")
        except httpx.HTTPError:
            continue
        if response.status_code == 200:
            return str(response.url)
    return None


def _dedup_by_name(people: list[Person]) -> list[Person]:
    """Case-insensitive, order-preserving - same reasoning as
    careers_page's title dedup: a team page commonly repeats an entry
    across a summary grid and a detail card."""
    seen: set[str] = set()
    deduped: list[Person] = []
    for person in people:
        key = person.name.strip().lower()
        if person.name.strip() and key not in seen:
            seen.add(key)
            deduped.append(person)
    return deduped


async def _extract_team_page_people(team_url: str, provider: BaseLLMProvider) -> list[Person]:
    markdown = await scrape(team_url)
    extraction = await provider.generate_structured(
        _TEAM_PAGE_EXTRACTION_PROMPT.format(page=markdown[:_MAX_PAGE_CHARS_FOR_EXTRACTION]),
        _ExtractedPeople,
    )
    return [Person(**person.model_dump(), source="team-page") for person in extraction.people]


def _linkedin_profile_urls(urls: list[str]) -> list[str]:
    """Search results include company pages, job posts, and other noise -
    only an actual profile URL is worth a scrape."""
    seen: set[str] = set()
    profiles: list[str] = []
    for url in urls:
        if "linkedin.com/in/" in url and url not in seen:
            seen.add(url)
            profiles.append(url)
    return profiles


async def _find_linkedin_profile_urls(name_hint: str, client: httpx.AsyncClient) -> list[str]:
    results = await asyncio.gather(
        *(search(query.format(name=name_hint), client) for query in _LINKEDIN_SEARCH_QUERIES),
        return_exceptions=True,
    )
    urls: list[str] = []
    for result in results:
        if isinstance(result, list):
            urls.extend(hit.url for hit in result)
    return _linkedin_profile_urls(urls)[:_MAX_LINKEDIN_PROFILES]


def _company_context(domain: str, name_hint: str, homepage: HomepageResult | None) -> str:
    """What the LLM extraction step is told to verify each profile against.
    A generic name_hint alone ("Recall") is exactly what let a different
    company through in the first place - the homepage's own title/
    description is independent, scraped-not-guessed signal for what this
    company actually does, which is what a same-name mismatch (a knowledge
    base vs. a blockchain network vs. a records-management brand) actually
    looks like from the outside."""
    context = f"{name_hint} ({domain})"
    description = " - ".join(
        filter(
            None, [homepage.title if homepage else None, homepage.description if homepage else None]
        )
    )
    return f"{context}, described on its own homepage as: {description}" if description else context


async def _extract_linkedin_people(
    profile_urls: list[str], provider: BaseLLMProvider, company_context: str
) -> list[Person]:
    scraped = await asyncio.gather(*(scrape(url) for url in profile_urls), return_exceptions=True)
    blocks = [
        f"URL: {url}\n{markdown}"
        for url, markdown in zip(profile_urls, scraped, strict=True)
        if isinstance(markdown, str)
    ]
    if not blocks:
        return []
    profiles_text = "\n\n---\n\n".join(blocks)[:_MAX_PAGE_CHARS_FOR_EXTRACTION]
    extraction = await provider.generate_structured(
        _LINKEDIN_PROFILE_EXTRACTION_PROMPT.format(
            company_context=company_context, profiles=profiles_text
        ),
        _ExtractedPeople,
    )
    return [Person(**person.model_dump(), source="linkedin-search") for person in extraction.people]


async def find_company_people(
    domain: str,
    company_name_hint: str | None,
    provider: BaseLLMProvider,
    client: httpx.AsyncClient,
    homepage: HomepageResult | None = None,
) -> PeopleResult:
    """Caller decides when this is worth running; this always attempts it
    given a domain. An empty PeopleResult (no team page, nobody named) is a
    normal outcome, not a failure - same as a hiring probe finding no
    roles.

    `homepage` is optional (Tier 2 only needs it when it actually fires) but
    matters a lot when it's there - see _company_context."""
    people: list[Person] = []

    team_url = await find_team_page_url(domain, client)
    if team_url is not None:
        people = await _extract_team_page_people(team_url, provider)

    if len(people) < _TIER2_TRIGGER_THRESHOLD:
        name_hint = company_name_hint or company_name(domain)
        profile_urls = await _find_linkedin_profile_urls(name_hint, client)
        if profile_urls:
            company_context = _company_context(domain, name_hint, homepage)
            linkedin_people = await _extract_linkedin_people(
                profile_urls, provider, company_context
            )
            existing_names = {p.name.strip().lower() for p in people}
            people.extend(
                p for p in linkedin_people if p.name.strip().lower() not in existing_names
            )

    return PeopleResult(people=_dedup_by_name(people)[:_MAX_EXTRACTED_PEOPLE])
