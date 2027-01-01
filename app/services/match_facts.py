"""What a saved job says about itself (place, remote or office, pay) and the one
thing most likely to count against the person. Pure: read off the posting and the
score, never guessed."""

from __future__ import annotations

import re

from app.pipelines.state import ProfileSnapshot
from app.schemas.job_match import JobFacts, Workplace
from app.schemas.sourcing import SourcingDiscoveredPosting
from app.services import match_fit
from app.services.match_score import MatchScore
from app.utils.countries import country_name, is_hub_city, one_commute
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
# One amount is pay only when a pay word leads straight to it: "Salary: from £32,000".
_ONE_AMOUNT = re.compile(
    r"\b(?:salary|salaries|remuneration|compensation|"
    r"(?<!s )pay(?=\s*(?:[:(–-]|is\b|from\b|starts?\b)))"
    r"(?:\s*(?:[:(–-]|(?:is|of|range|band|package|circa|around|starts|starting)\b))*\s*"
    r"(?P<bound>(?:from|at|up\s+to)\b)?\s*"
    rf"(?P<shown>{_CURRENCY}\s?(?P<amount>{_AMOUNT}))(?![\d,.]*\d)(?P<more>\+)?"
    rf"(?!\s?(?:-|–|—|to)\s?(?:{_CURRENCY}\s?)?\d)(?!\s?(?:[mb]n?|million|billion|bonus|sign|funds?|budget|pool)\b)"
    r"(?P<period>\s?(?:per|a|/)\s?(?:year|annum|month|yr)\b)?",
    re.I,
)
# Yearly pay is never this low: a smaller amount is pay only when it says it is monthly.
_LEAST_YEARLY = 10_000
_DAY = r"[1-5]|one|two|three|four|five"
_DAY_COUNT = rf"\b(?P<days>{_DAY})(?:\s?(?:-|–|to|or)\s?(?P<most>{_DAY}))?\+?\s+"
_A_WEEK = r"\s*(?:a|per|each|every|/)\s*week"
_IN_OFFICE = (
    r"(?:(?:in|at|from)\s+(?:the|our|an)\s+(?:[\w&-]+\s+){0,2}?office|on-?\s?site|in-office)"
)
_OFFICE_DAYS = (
    re.compile(rf"{_DAY_COUNT}days?{_A_WEEK}\s+(?:based\s+|working\s+)?{_IN_OFFICE}\b", re.I),
    re.compile(
        rf"{_DAY_COUNT}(?:(?:office|on-?\s?site)\s+days|days?\s+{_IN_OFFICE}){_A_WEEK}\b", re.I
    ),
    re.compile(
        rf"\b(?:office|on-?\s?site)\s+(?:for\s+)?(?:at\s+least\s+|a\s+minimum\s+of\s+)?"
        rf"{_DAY_COUNT}days?{_A_WEEK}\b",
        re.I,
    ),
)
_DIGITS = {"one": "1", "two": "2", "three": "3", "four": "4", "five": "5"}
# How the work is done, written beside the city: "Hybrid - Leeds", "Leeds (On-site)".
_WAY = r"(?:hybrid|on-?\s?site|in-office|flexible)"
_WAY_BESIDE = re.compile(rf"^\s*{_WAY}\b[\s:/–—(-]+|[\s:/–—(-]+{_WAY}\)?\s*$", re.I)
# Not a town, though a board may file it like one: "Multiple Locations, United Kingdom".
_NO_CITY = re.compile(r"\b(multiple|various|several|any|flexible|nationwide|locations?)\b", re.I)


def facts(
    posting: SourcingDiscoveredPosting, result: MatchScore | None, profile: ProfileSnapshot
) -> JobFacts:
    workplace = workplace_of(posting)
    away = elsewhere(posting, workplace, profile)
    return JobFacts(
        place=place(posting),
        workplace=workplace,
        salary=salary(posting.description),
        office_days=office_days(posting.description),
        gap=away or (gap(result) if result else None),
        other_city=away is not None,
    )


def workplace_of(posting: SourcingDiscoveredPosting) -> Workplace | None:
    stated = _WORKPLACES.get((posting.workplace_type or "").strip().lower())
    if stated is None and (
        match_fit.open_worldwide(posting)
        or any(_REMOTE.search(place) for place in posting.locations)
    ):
        return "remote"
    return stated


def place(posting: SourcingDiscoveredPosting) -> str | None:
    """The posting's own first location, tidied; its country when it names no place."""
    if match_fit.open_worldwide(posting):
        return "Worldwide"
    for raw in posting.locations:
        # Said once, by the workplace beside it: "Worldwide – Remote" is a place and a way.
        named = _OFFICE.sub("", _WAY_BESIDE.sub("", _REMOTE.sub(" ", raw))).strip() or raw
        parts = [" ".join(part.split()) for part in named.split(",")]
        text = ", ".join(dict.fromkeys(part for part in parts if part))
        if city_of(text):
            text = city_and_country(text) or text
            words = (_cased(w) for w in text.split(", "))
            text = ", ".join(words)
        if text:
            more = len({p.strip().lower() for p in posting.locations if p.strip()}) - 1
            return text[:_MAX_PLACE] + (f" and {more} more" if more > 0 else "")
    return (country_name(posting.country) or None) if posting.country else None


def _cased(word: str) -> str:
    """ "LONDON" is London; a short code like UK, or a region like EMEA, stays as it is."""
    shouted = word.isupper() and len(word) > 3 and not match_fit.names_a_region(word)
    return word.title() if shouted else word


def elsewhere(
    posting: SourcingDiscoveredPosting, workplace: Workplace | None, profile: ProfileSnapshot
) -> str | None:
    """A job in another city of the person's own country fits their search and still
    means moving: said, never left to the place line. A posting that does not say how
    it is done counts too, once its place is clearly a city."""
    home = city_of(profile.location)
    if workplace == "remote" or not home:
        return None
    if any(map(_wider_than_a_city, posting.locations)):
        return None
    if workplace is None and not all(map(_clearly_a_city, posting.locations)):
        return None
    if "relocation" in {preference.lower() for preference in profile.work_preference}:
        return None
    places = [_OFFICE.sub("", _WAY_BESIDE.sub("", place)) for place in posting.locations]
    cities = [city for city in map(city_of, places) if city]
    # Boards write "Berlin Office" and "Berlin HQ": the name anywhere in the place counts.
    listed = " ".join(posting.locations)
    if any(one_commute(home, city) for city in cities):
        return None
    if not cities or re.search(rf"\b{re.escape(home)}\b", listed, re.I):
        return None
    return f"In {cities[0].title() if cities[0].isupper() else cities[0]}, not {home}"


def _clearly_a_city(location: str) -> bool:
    """ "Coventry, England" or "London", never a name that could be a region."""
    city = city_of(_OFFICE.sub("", _WAY_BESIDE.sub("", location)))
    return city is not None and (is_hub_city(city) or "," in location)


def _wider_than_a_city(location: str) -> bool:
    """ "EMEA", "Worldwide" or "Multiple Locations": nowhere to compare with home."""
    named = _WAY_BESIDE.sub("", location)
    return match_fit.names_a_region(named) or bool(_NO_CITY.search(named))


def salary(text: str | None) -> str | None:
    """The pay the posting states: a range, or one amount a pay word introduces. A bare
    amount is left out: it is as often funding, a bonus or revenue as pay. So is a range
    too wide to be one job's."""
    for found in _SALARY.finditer(text or ""):
        low, high = (_number(amount) for amount in found.group("low", "high"))
        if low <= high <= low * _WIDEST_RANGE:
            return " ".join(found.group(0).split())
    for found in _ONE_AMOUNT.finditer(text or ""):
        period = found.group("period") or ""
        if _number(found.group("amount")) < _LEAST_YEARLY and "month" not in period.lower():
            continue
        bound = " ".join((found.group("bound") or "").lower().split())
        lead = "Up to " if bound == "up to" else "From " if bound or found.group("more") else ""
        return " ".join(f"{lead}{found.group('shown')}{period}".split())
    return None


def office_days(text: str | None) -> str | None:
    """How many days a week it asks for in the office, when it says so."""
    for pattern in _OFFICE_DAYS:
        found = pattern.search(text or "")
        if found:
            days, most = (_DIGITS.get((n or "").lower(), n) for n in found.group("days", "most"))
            count = f"{days} to {most}" if most else days
            return f"{count} {'day' if count == '1' else 'days'} a week in the office"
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
