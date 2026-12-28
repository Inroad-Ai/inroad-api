"""Who works at the company's office in another country than the job. Their own
site says so in the page's address: "wateraid.org/bd/our-people" is Bangladesh."""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Protocol
from urllib.parse import urlsplit

from app.utils.countries import country_code
from app.utils.domain import normalize_domain

_FOLDER = re.compile(r"^/([a-z]{2})/", re.I)
# "/de/" is as often German as Germany: a folder that also names a language says nothing.
_LANGUAGE_CODES = (
    "ar be bg bn ca da de es et fi fr hr hu id is it lt lv ms mt nl no pl pt ro ru "
    "sk sl sr sv th tr"
)
_LANGUAGES = frozenset(_LANGUAGE_CODES.split())
_ALIASES = {"uk": "GB"}
# They answer for every office, whichever one's page lists them.
_WHOLE_COMPANY = re.compile(r"\b(?:founder|co-founder|ceo|chief|president|owner)\b", re.I)


class Listed(Protocol):
    name: str
    title: str | None
    source_url: str | None


def names(
    people: Iterable[Listed], *, domain: str, place: str | None, workplace: str | None
) -> frozenset[str]:
    """Nobody when the job is remote or its country is unknown: never guessed."""
    country = country_code(place)
    if country is None or workplace == "remote":
        return frozenset()
    return frozenset(
        person.name
        for person in people
        if (office := _office(person.source_url, domain))
        and office != country
        and not _WHOLE_COMPANY.search(person.title or "")
    )


def _office(url: str | None, domain: str) -> str | None:
    if not url:
        return None
    site = normalize_domain(url)
    folder = _FOLDER.match(urlsplit(url).path)
    if folder is None or not (site == domain or site.endswith(f".{domain}")):
        return None
    code = folder.group(1).lower()
    return None if code in _LANGUAGES else _ALIASES.get(code) or country_code(code)
