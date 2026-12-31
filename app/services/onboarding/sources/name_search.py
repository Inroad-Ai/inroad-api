"""Searches the public web for a person by name, through Tavily's search API.

Tavily is the only provider used here: its terms allow use inside a product. They also
let it keep a search and learn from it, so a search runs only when the person asks and
the request holds the name and one detail, never the email address. Pages are not
opened: only the address and title of a result are used."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import unicodedata
from dataclasses import dataclass
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import httpx

from app.core.settings import settings
from app.services.onboarding.sources import portfolio

logger = logging.getLogger(__name__)

_API = "https://api.tavily.com/search"
_TIMEOUT_SECONDS = 12.0
_RESULTS = 10
_MAX_MATCHES = 8
_MAX_URL = 500
_MAX_TITLE = 200
_PROFILE_KINDS = frozenset({"linkedin", "github", "x"})

# They sell or republish personal contact details, or are private social pages.
_BLOCKED_HOSTS = frozenset(
    {
        "advancedbackgroundchecks.com",
        "ancestry.com",
        "apollo.io",
        "beenverified.com",
        "contactout.com",
        "facebook.com",
        "fastpeoplesearch.com",
        "findagrave.com",
        "instagram.com",
        "instantcheckmate.com",
        "intelius.com",
        "legacy.com",
        "lusha.com",
        "mylife.com",
        "nuwber.com",
        "peekyou.com",
        "pipl.com",
        "radaris.com",
        "rocketreach.co",
        "signalhire.com",
        "spokeo.com",
        "thatsthem.com",
        "tiktok.com",
        "truepeoplesearch.com",
        "truthfinder.com",
        "whitepages.com",
        "zabasearch.com",
        "zoominfo.com",
    }
)
# Never collected about anyone, whoever the page turns out to be about.
_SENSITIVE = re.compile(
    r"\b(obituar(?:y|ies)|funeral|passed away|arrest(?:ed|s)?|convicted|sentenced|indicted|"
    r"mugshots?|divorced?|bankruptcy|diagnos(?:ed|is)|cancer|pregnan(?:t|cy)|home address)\b"
)
_CONTACT = re.compile(r"[\w.+-]+@[\w-]+\.\w+|\+?\d[\d\s().-]{8,}\d")
_TRACKING = re.compile(r"^(utm_\w+|fbclid|gclid|igshid|mc_cid|mc_eid)$")
_COMPANY_FORM = re.compile(r"[\s,]+(inc|ltd|llc|limited|gmbh|corp|plc|pvt\.? ltd)\.?$", re.I)

_LABELS = (
    ("Podcast", re.compile(r"\b(podcast|episode)\b")),
    ("Interview", re.compile(r"\binterview(?:s|ed)?\b")),
    ("Talk", re.compile(r"\b(talk|keynote|speakers?|conference|webinar|panel|meetup)\b")),
)
_PROFILE_LABELS = {"linkedin": "LinkedIn", "github": "GitHub", "x": "X"}


class NameSearchFailed(Exception):
    """No search was answered. The message is a status or an error type, nothing more."""


@dataclass(frozen=True)
class Person:
    first_name: str
    last_name: str
    company: str | None
    city: str | None

    @property
    def name(self) -> str:
        return " ".join(f"{self.first_name} {self.last_name}".split())

    @property
    def detail(self) -> str | None:
        return self.company or self.city


@dataclass(frozen=True)
class Hit:
    url: str
    title: str
    text: str


@dataclass(frozen=True)
class Match:
    kind: str
    url: str
    title: str
    reason: str


def plain(value: str | None) -> str:
    """Case, accents and spacing do not change who or what a name refers to."""
    split = unicodedata.normalize("NFKD", value or "")
    bare = "".join(c for c in split if not unicodedata.combining(c))
    return " ".join(bare.casefold().split())


def person(
    *, first_name: str, last_name: str, company: str | None, location: str | None
) -> Person | None:
    """None when there is too little to tell this person from others with the name."""
    if not re.search(r"\w", first_name) or not re.search(r"\w", last_name):
        return None
    firm = _COMPANY_FORM.sub("", " ".join((company or "").split())) or None
    city = " ".join((location or "").split(",")[0].split()) or None
    found = Person(first_name, last_name, firm, city)
    return found if found.detail else None


def queries(who: Person) -> list[str]:
    base = f'"{who.name}" {who.detail}'[:180]
    return [base, f"{base} talk podcast interview"]


def label(kind: str, title: str) -> str:
    if kind in _PROFILE_LABELS:
        return _PROFILE_LABELS[kind]
    text = plain(title)
    return next((name for name, words in _LABELS if words.search(text)), "Page")


def url_key(url: str) -> str:
    """One address written two ways gets one key."""
    parts = urlsplit(url)
    host = (parts.hostname or "").removeprefix("www.")
    text = f"{host}{parts.path.rstrip('/')}?{parts.query}".casefold()
    return hashlib.sha256(text.encode()).hexdigest()


def _host_in(host: str, hosts: frozenset[str] | set[str]) -> bool:
    return any(host == name or host.endswith(f".{name}") for name in hosts)


def _clean_url(raw: str) -> str | None:
    try:
        parts = urlsplit(raw.strip())
        host = parts.hostname
    except ValueError:
        return None
    if parts.scheme not in {"http", "https"} or not host or parts.username or parts.password:
        return None
    query = urlencode(
        [
            (k, v)
            for k, v in parse_qsl(parts.query, keep_blank_values=True)
            if not _TRACKING.match(k)
        ]
    )
    url = urlunsplit((parts.scheme, parts.netloc, parts.path, query, ""))
    return url if len(url) <= _MAX_URL else None


def _name_pattern(who: Person) -> re.Pattern[str]:
    """First and last name together, with room for a middle name or initial. A joining
    word between them means two people: "Ada and Grace Lovelace"."""
    first, last = re.escape(plain(who.first_name)), re.escape(plain(who.last_name))
    middle = r"(?:\s+(?!(?:and|or|of|at|with|for|in|to|vs|y|et|und)\s)[\w.'-]+){0,2}"
    return re.compile(rf"(?<!\w){first}{middle}\s+{last}(?!\w)")


def _mentions(text: str, value: str | None) -> bool:
    return bool(value) and bool(re.search(rf"(?<!\w){re.escape(plain(value))}(?!\w)", text))


def pick(who: Person, hits: list[Hit], *, own_hosts: set[str]) -> list[Match]:
    """Results that carry the whole name and the company or city. A name on its own is
    never enough. Profiles come first, then pages that name the company."""
    name = _name_pattern(who)
    found: dict[str, Match] = {}
    for hit in hits:
        url = _clean_url(hit.url)
        title = " ".join(hit.title.split())[:_MAX_TITLE]
        if url is None or not title:
            continue
        host = (urlsplit(url).hostname or "").lower().removeprefix("www.")
        if _host_in(host, _BLOCKED_HOSTS) or _host_in(host, own_hosts):
            continue
        heading, body = plain(title), plain(hit.text)
        text = f"{heading} | {body}"  # The bar stops a name running from one into the other.
        if not name.search(text) or _SENSITIVE.search(text) or _CONTACT.search(title):
            continue

        company, city = _mentions(text, who.company), _mentions(text, who.city)
        if not company and not city:
            continue
        kind = "page"
        if link := portfolio.profile_link(url):
            # Someone else's profile can mention them, so the name has to be the page's own.
            if link[0] not in _PROFILE_KINDS or not name.search(heading):
                continue
            # "github.com/acme/tool" is a repository, not the person's account.
            if link[0] == "github" and "/" in urlsplit(url).path.strip("/"):
                continue
            kind, url = link
        reason = f"Mentions {who.company if company else who.city}"
        found.setdefault(url_key(url), Match(kind, url, title, reason))

    def order(match: Match) -> tuple[bool, bool]:
        return match.kind == "page", match.reason != f"Mentions {who.company}"

    return sorted(found.values(), key=order)[:_MAX_MATCHES]


async def _ask(http: httpx.AsyncClient, query: str) -> list[Hit]:
    try:
        response = await http.post(
            _API,
            json={
                "query": query,
                "exact_match": True,
                "search_depth": "basic",
                "max_results": _RESULTS,
            },
            headers={"Authorization": f"Bearer {settings.tavily_api_key}"},
            timeout=_TIMEOUT_SECONDS,
        )
        body = response.json() if response.status_code == 200 else None
    except (httpx.HTTPError, ValueError) as exc:
        raise NameSearchFailed(type(exc).__name__) from exc
    if not isinstance(body, dict):
        raise NameSearchFailed(f"status {response.status_code}")
    results = body.get("results")
    return [
        Hit(
            url=item["url"], title=str(item.get("title") or ""), text=str(item.get("content") or "")
        )
        for item in (results if isinstance(results, list) else [])
        if isinstance(item, dict) and isinstance(item.get("url"), str)
    ]


async def search(http: httpx.AsyncClient, who: Person, *, own_hosts: set[str]) -> list[Match]:
    """Two searches, two credits. One answer is enough."""
    answers = await asyncio.gather(
        *(_ask(http, query) for query in queries(who)), return_exceptions=True
    )
    hits: list[Hit] = []
    failures: list[NameSearchFailed] = []
    for answer in answers:
        if isinstance(answer, NameSearchFailed):
            failures.append(answer)
        elif isinstance(answer, BaseException):
            raise answer
        else:
            hits += answer
    if failures:
        # The reason only: the query holds the person's name.
        logger.warning(
            "name search: %d of %d failed (%s)", len(failures), len(answers), failures[0]
        )
    if len(failures) == len(answers):
        raise failures[0]
    return pick(who, hits, own_hosts=own_hosts)
