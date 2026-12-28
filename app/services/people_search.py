"""One question to inroad-sourcing's public web people search: who at this company
could answer about this job. It gets the company and the job titles to look for,
never anything about the person asking."""

from __future__ import annotations

import re
import time
from datetime import UTC, datetime
from typing import Any
from urllib.parse import unquote, urlsplit
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.models.person import Person as PersonModel
from app.schemas.dossier import Person
from app.schemas.sourcing import TERMINAL_STATUSES, SourcingRunStatus
from app.services import contact_picker
from app.services.sourcing_client import (
    SCOPE_RESEARCH_COLLECT,
    SCOPE_RESEARCH_READ,
    SourcingClient,
)
from app.utils.countries import country_code
from app.utils.domain import normalize_domain

SOURCE = "web-search"
POLL_SECONDS = 2.0
_WORD = re.compile(r"[^\W_]+")
_FORMER = re.compile(r"\b(?:former|formerly|previously|ex)\b", re.I)
_APPOINTED = re.compile(
    r"^(?P<by>.{2,60}?)\s(?:appoints?|hires|names|recruits|welcomes)\s|\bjoins\s(?P<to>.{2,60})",
    re.I,
)
# "/2019/05/" and "/220216_name.pdf": the date a page carries in its own address.
_YEAR = re.compile(r"(?<!\d)(20[0-3]\d)(?!\d)")
_DATE_STAMP = re.compile(r"/(\d{2})(?:0[1-9]|1[0-2])(?:[0-2]\d|3[01])[_-]")
_OLDEST_PAGE_YEARS = 2
_TEAM_PAGE = re.compile(r"/(?:our|the|meet-the|meet-our)?-?(?:team|people|staff|leadership)/", re.I)
_JOINING = frozenset({"in", "at", "for", "and", "on", "to", "from", "with", "near"})
_OTHER_DIRECTORY = re.compile(r"\.(?:gov|edu|mil|ac)(?:\.[a-z]{2})?$")
# Written after a name on one page and left off on the next.
_LEGAL_WORDS = "inc llc ltd limited gmbh ag se sa sas bv nv plc corp corporation co company"
_LEGAL = frozenset(f"{_LEGAL_WORDS} group ab oy".split())


class _Links(BaseModel):
    model_config = ConfigDict(extra="ignore")

    linkedin: str | None = None


class _Source(BaseModel):
    model_config = ConfigDict(extra="ignore")

    url: str
    quote: str = ""


class FoundOnWeb(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str
    title: str | None = None
    org: str | None = None
    org_domain: str | None = None
    # "current" when a page shows them there now, "unclear" when none says.
    at_employer: str | None = None
    links: _Links = Field(default_factory=_Links)
    sources: list[_Source] = Field(default_factory=list)


class WebPeopleSearch(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: UUID
    status: SourcingRunStatus
    people: list[FoundOnWeb] = Field(default_factory=list)

    @property
    def is_terminal(self) -> bool:
        return self.status in TERMINAL_STATUSES


class WebPeopleClient(SourcingClient):
    async def search(self, body: dict[str, Any], *, timeout: float) -> WebPeopleSearch:
        response = await self._send(
            "POST",
            "/v1/people-searches",
            scope=SCOPE_RESEARCH_COLLECT,
            json=body,
            expected=(200, 202),
        )
        search = self._parse(response, WebPeopleSearch, "people search")
        if search.is_terminal:
            return search

        async def read() -> WebPeopleSearch:
            answer = await self._send(
                "GET",
                f"/v1/people-searches/{search.id}",
                scope=SCOPE_RESEARCH_READ,
                expected=(200,),
            )
            return self._parse(answer, WebPeopleSearch, "people search")

        return await self._poll(
            read, "people search", max_interval=POLL_SECONDS, timeout=timeout, clock=time.monotonic
        )


def request_body(*, run_id: UUID, company: str, domain: str, title: str) -> dict[str, Any]:
    """The plan is given, so nothing is spent on working one out."""
    others = [other for other in ("Recruiter", "Head of Talent") if other != title]
    return {
        "request_id": f"job-people:{run_id}",
        "who": f"{title} or recruiter at {company}"[:200],
        "why": "",
        # Each person found is looked up by name, and left out when they moved on.
        "employer": {"name": company[:200], "domain": domain},
        "plan": {
            "kinds": ["other"],
            "roles": [title],
            "role_synonyms": others,
            "topics": [company],
            "queries": [
                f'"{company}" "{title}"',
                f'"{company}" recruiter OR "talent acquisition"',
                f'"{company}" {title} interview OR speaker',
                f"site:{domain} team {title}",
            ],
        },
    }


def people_at(
    found: list[FoundOnWeb], *, company: str, domain: str, country: str | None = None
) -> list[Person]:
    """Only people a page places at this very company: "WaterAid Nigeria" is not
    WaterAid, and a shared first word is not the same employer. `country` is the job's:
    a page about the company's branch there is about the right one. Someone confirmed
    to be there now leaves out those who could not be."""
    kept: list[Person] = []
    confirmed: list[Person] = []
    for person in found:
        if any(_works_elsewhere(s, domain) or _branch(s, company, country) for s in person.sources):
            continue
        proof = next((s for s in person.sources if _speaks_for(s, person, company, domain)), None)
        page = proof.url if proof else None
        if not page or not person.title or len(person.name.split()) < 2:
            continue
        same_site = bool(person.org_domain) and normalize_domain(person.org_domain) == domain
        if not same_site and _name(person.org) not in {_name(company), _name(domain.split(".")[0])}:
            continue
        listed = Person(
            name=person.name.strip(),
            role_category=contact_picker.role_category(person.title),
            title=person.title,
            linkedin_url=person.links.linkedin,
            source=SOURCE,
            source_url=page,
        )
        kept.append(listed)
        if person.at_employer == "current":
            confirmed.append(listed)
    return confirmed or kept


def reason(text: str, person: PersonModel, *, domain: str) -> str:
    """Named somewhere else than the company's own team page, its blog included:
    said, so nobody writes to someone who has moved on without checking."""
    if person.source != SOURCE:
        return text
    where = normalize_domain(person.source_url) if person.source_url else None
    if where and _own(where, domain) and _TEAM_PAGE.search(f"{urlsplit(person.source_url).path}/"):
        return text
    return f"{text} Named on {where or 'a public page'}, so check they still work there."


def _own(site: str, domain: str) -> bool:
    return site == domain or site.endswith(f".{domain}")


def _speaks_for(source: _Source, person: FoundOnWeb, company: str, domain: str) -> bool:
    site = normalize_domain(source.url)
    if _own(site, domain):
        return _still_there(source, company)
    # A city's or a university's own directory lists its own staff.
    if _OTHER_DIRECTORY.search(site):
        return False
    # "Rachel Dewyngaert Workman" is a surname, not someone at Workman.
    surname = rf"\b{re.escape(person.name)}\s+{re.escape(company)}\b"
    if re.search(surname, source.quote, re.I):
        return False
    return _still_there(source, company)


def _works_elsewhere(source: _Source, domain: str) -> bool:
    """Another organisation's own team page: that is where they work now."""
    if _own(normalize_domain(source.url), domain):
        return False
    return bool(_TEAM_PAGE.search(urlsplit(source.url).path))


def _branch(source: _Source, company: str, country: str | None) -> bool:
    """ "wateraid-nigeria" in the address or the text: the company's branch in another
    country than the job's."""
    text = f"{unquote(urlsplit(source.url).path)} {source.quote}"
    words = " ".join(_WORD.findall(text.lower()))
    name = " ".join(_WORD.findall(company.lower()))
    for found in re.finditer(rf"\b{re.escape(name)} (\w+)(?: (\w+))?", words):
        first, second = found.group(1), found.group(2)
        if first in _JOINING:
            continue
        code = _named_country(f"{first} {second}" if second else first) or _named_country(first)
        if code and code != country:
            return True
    return False


def _named_country(words: str) -> str | None:
    # A two-letter word is a word ("it", "in"), not a country's code.
    if words == "uk":
        return "GB"
    return country_code(words) if len(words) > 2 else None


def _still_there(source: _Source, company: str) -> bool:
    """Whether a page can speak for today. One that says another employer appointed
    them, or calls them a former colleague, shows they left; one dated years ago in
    its own address shows only where they were."""
    if _FORMER.search(source.quote):
        return False
    moved = _APPOINTED.search(source.quote)
    if moved:
        employer = moved.group("by") or moved.group("to") or ""
        if _name(company) not in _name(employer):
            return False
    year = _YEAR.search(source.url)
    stamp = _DATE_STAMP.search(source.url)
    written = int(year.group(1)) if year else 2000 + int(stamp.group(1)) if stamp else None
    return written is None or written >= datetime.now(UTC).year - _OLDEST_PAGE_YEARS


def _name(value: str | None) -> str:
    words = _WORD.findall((value or "").lower())
    return "".join(word for word in words if word not in _LEGAL) or "?"
