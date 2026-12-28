"""What a saved job says about itself (place, remote or office, pay) and the one
thing most likely to count against the person. Pure: read off the posting and the
score, never guessed."""

from __future__ import annotations

import re

from app.pipelines.state import ProfileSnapshot
from app.schemas.job_match import JobFacts, Workplace
from app.schemas.sourcing import SourcingDiscoveredPosting
from app.services.match_score import MatchScore
from app.utils.countries import country_name, one_commute
from app.utils.places import city_and_country, city_of

_MAX_PLACE = 80
_WORKPLACES: dict[str, Workplace] = {
    "remote": "remote",
    "hybrid": "hybrid",
    "onsite": "onsite",
    "on_site": "onsite",
    "on-site": "onsite",
    "in_person": "onsite",
}
_OFFICE = re.compile(r"\s+(?:office|hq|headquarters)\b", re.I)
_REMOTE = re.compile(r"[\s(–—-]*\bremote\b[\s)–—-]*", re.I)
_AMOUNT = r"\d{1,3}(?:[,.]\d{3})+|\d{2,3}\s?[kK]|\d{4,6}"
# A posting for one job rarely pays its top over three times its bottom.
_WIDEST_RANGE = 3
_CURRENCY = r"(?:US\$|C\$|A\$|[$£€]|USD|EUR|GBP|CAD|AUD|AED|PKR|SAR|CHF|INR)"
_SALARY = re.compile(
    rf"{_CURRENCY}\s?(?P<low>{_AMOUNT})\s?(?:-|–|—|to)\s?(?:{_CURRENCY}\s?)?(?P<high>{_AMOUNT})"
    rf"(?:\s?(?:{_CURRENCY}))?(?:\s?(?:per|a|/)\s?(?:year|annum|month|yr))?"
)


def facts(
    posting: SourcingDiscoveredPosting, result: MatchScore | None, profile: ProfileSnapshot
) -> JobFacts:
    workplace = workplace_of(posting)
    return JobFacts(
        place=place(posting),
        workplace=workplace,
        salary=salary(posting.description),
        gap=elsewhere(posting, workplace, profile) or (gap(result) if result else None),
    )


def workplace_of(posting: SourcingDiscoveredPosting) -> Workplace | None:
    stated = _WORKPLACES.get((posting.workplace_type or "").strip().lower())
    if stated is None and any(_REMOTE.search(place) for place in posting.locations):
        return "remote"
    return stated


def place(posting: SourcingDiscoveredPosting) -> str | None:
    """The posting's own first location, tidied; its country when it names no place."""
    for raw in posting.locations:
        # Said once, by the workplace beside it: "Worldwide – Remote" is a place and a way.
        named = _OFFICE.sub("", _REMOTE.sub(" ", raw)).strip() or raw
        parts = [" ".join(part.split()) for part in named.split(",")]
        text = ", ".join(dict.fromkeys(part for part in parts if part))
        if city_of(text):
            text = city_and_country(text) or text
            # "LONDON, SE1 8UG" is London; a short code like UK stays as it is.
            words = (w.title() if w.isupper() and len(w) > 3 else w for w in text.split(", "))
            text = ", ".join(words)
        if text:
            more = len({p.strip().lower() for p in posting.locations if p.strip()}) - 1
            return text[:_MAX_PLACE] + (f" and {more} more" if more > 0 else "")
    return (country_name(posting.country) or None) if posting.country else None


def elsewhere(
    posting: SourcingDiscoveredPosting, workplace: Workplace | None, profile: ProfileSnapshot
) -> str | None:
    """A job done in person in another city of the person's own country fits their
    search and still means moving: said, never left to the place line."""
    home = city_of(profile.location)
    if workplace not in ("onsite", "hybrid") or not home:
        return None
    if "relocation" in {preference.lower() for preference in profile.work_preference}:
        return None
    places = [_OFFICE.sub("", place) for place in posting.locations]
    cities = [city for city in map(city_of, places) if city]
    # Boards write "Berlin Office" and "Berlin HQ": the name anywhere in the place counts.
    listed = " ".join(posting.locations)
    if any(one_commute(home, city) for city in cities):
        return None
    if not cities or re.search(rf"\b{re.escape(home)}\b", listed, re.I):
        return None
    return f"In {cities[0].title() if cities[0].isupper() else cities[0]}, not {home}"


def salary(text: str | None) -> str | None:
    """A pay range the posting states. One bare amount is left out: it is as often
    funding, a bonus or revenue as pay. So is a range too wide to be one job's."""
    for found in _SALARY.finditer(text or ""):
        low, high = (_number(amount) for amount in found.group("low", "high"))
        if low <= high <= low * _WIDEST_RANGE:
            return " ".join(found.group(0).split())
    return None


def _number(amount: str) -> int:
    digits = int(re.sub(r"\D", "", amount))
    return digits * 1000 if amount.strip().lower().endswith("k") else digits


def gap(result: MatchScore) -> str | None:
    if result.missing:
        named = " and ".join(result.missing[:2])
        more = len(result.missing) - 2
        extra = f" and {more} more" if more > 0 else ""
        if extra:
            named = ", ".join(result.missing[:2])
        verb = "is" if len(result.missing) == 1 else "are"
        return f"Asks for {named}{extra}, which {verb} not on your profile"
    level = next((p for p in result.parts if p.name == "Level"), None)
    if level is not None and level.value is not None and level.value < 1:
        return f"Asks for {level.detail[0].lower()}{level.detail[1:]}"
    return None
