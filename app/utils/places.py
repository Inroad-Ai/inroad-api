"""City and country out of a profile's location, which people sometimes fill
with their full street address. Pure. A part that cannot be told from a street
or a neighbourhood is dropped: showing less is safe, showing a home is not."""

from __future__ import annotations

import re

from app.utils.countries import country_code, country_name, is_hub_city

# Regions people write between the city and the country.
_REGIONS = frozenset(
    """
    punjab|sindh|khyber pakhtunkhwa|kpk|balochistan|gilgit-baltistan|azad kashmir|
    islamabad capital territory|maharashtra|karnataka|tamil nadu|telangana|kerala|gujarat|
    uttar pradesh|west bengal|haryana|rajasthan|england|scotland|wales|northern ireland|
    greater london|greater manchester|cheshire|lancashire|merseyside|west midlands|
    west yorkshire|south yorkshire|north yorkshire|tyne and wear|cumbria|derbyshire|
    nottinghamshire|leicestershire|staffordshire|warwickshire|worcestershire|shropshire|
    gloucestershire|oxfordshire|buckinghamshire|berkshire|hertfordshire|bedfordshire|
    cambridgeshire|northamptonshire|lincolnshire|essex|kent|surrey|east sussex|west sussex|
    hampshire|wiltshire|dorset|somerset|devon|cornwall|
    ontario|quebec|british columbia|alberta|manitoba|nova scotia|
    saskatchewan|new south wales|victoria|queensland|western australia|south australia|
    tasmania|bavaria|hesse|north rhine-westphalia|baden-württemberg|catalonia|
    île-de-france|lombardy|north holland|south holland|leinster|munster|alabama|alaska|
    arizona|arkansas|california|colorado|connecticut|delaware|florida|georgia|hawaii|
    idaho|illinois|indiana|iowa|kansas|kentucky|louisiana|maine|maryland|massachusetts|
    michigan|minnesota|mississippi|missouri|montana|nebraska|nevada|new hampshire|
    new jersey|new mexico|north carolina|north dakota|ohio|oklahoma|oregon|pennsylvania|
    rhode island|south carolina|south dakota|tennessee|texas|utah|vermont|virginia|
    washington|west virginia|wisconsin|wyoming
    """.replace("\n", "")
    .replace("    ", "")
    .split("|")
)
_REGION_CODE = re.compile(r"^[A-Z]{2,3}$")
_STREET = re.compile(
    r"\d|\b(?:street|st|road|rd|avenue|ave|lane|ln|drive|dr|boulevard|blvd|house|flat|"
    r"apartment|apt|suite|unit|floor|block|phase|sector|plot|building|tower|colony|town|"
    r"society|villa|court|close|gardens|terrace|residency|residences|heights|mews|"
    r"crescent|square|p\.?\s?o\.?\s?box)\b",
    re.IGNORECASE,
)
# "Cape Town" and "George Town" are cities; "Model Town" is a neighbourhood.
_TOWN_CITIES = frozenset({"cape town", "george town", "st louis", "st petersburg"})
# "Lahore 54000", "London SW1A 1AA": the city with its postal code.
_LEADING_POSTCODE = re.compile(r"^\d{4,6}\s+(?=\D)")
# "St Albans" is a town, not a street.
_SAINT = re.compile(r"^st\.?\s+(?=\D)", re.IGNORECASE)
_POSTCODE = re.compile(r"[\s-]+(?=[A-Z0-9 -]*\d)[A-Z0-9]{2,8}(?:[ -][A-Z0-9]{2,4})?$")


def _is_street(part: str) -> bool:
    return part.lower() not in _TOWN_CITIES and bool(_STREET.search(_SAINT.sub("", part)))


def city_of(location: str | None) -> str | None:
    """The city, or None when only a street, a region or a country is given."""
    parts = [p for p in ((location or "").split(",")) if p.strip()]
    parts = [_POSTCODE.sub("", " ".join(p.split())) for p in parts]
    hub = next((p for p in reversed(parts) if is_hub_city(p)), None)
    if hub:
        return hub
    if len(parts) > 1 and country_code(parts[-1]):
        parts = parts[:-1]
    elif len(parts) == 1 and _is_country(parts[0]):
        return None
    region = len(parts) > 1 and (
        parts[-1].lower() in _REGIONS or bool(_REGION_CODE.match(parts[-1]))
    )
    last = parts[-2] if region else parts[-1] if parts else ""
    # "Washington, DC" is a city beside its region; "Punjab, Pakistan" is only a region.
    if not last or _is_street(last) or (not region and last.lower() in _REGIONS):
        return None
    return last


def city_and_country(location: str | None) -> str | None:
    """ "House 12, Street 4, DHA, Lahore, Punjab, Pakistan" is "Lahore, Pakistan"."""
    code = country_code(location or "")
    shown = [city_of(location), country_name(code) if code else None]
    return ", ".join(dict.fromkeys(p for p in shown if p)) or None


def home_place(location: str | None) -> str | None:
    """City, region and country as they were written, without the street:
    "House 12, Street 4, DHA, Lahore, Punjab, Pakistan" is "Lahore, Punjab, Pakistan".
    What a profile keeps and shows; a street says nothing a search can use."""
    parts = [" ".join(p.split()) for p in (location or "").split(",") if p.strip()]
    parts = [_LEADING_POSTCODE.sub("", _POSTCODE.sub("", p)) for p in parts]
    if not parts:
        return None
    hub = next((i for i in reversed(range(len(parts))) if is_hub_city(parts[i])), None)
    if hub is not None:
        kept = [parts[hub], *(p for p in parts[hub + 1 :] if not _is_street(p))]
    else:
        country = [parts.pop()] if len(parts) > 1 and _is_country(parts[-1]) else []
        # A town and its region at most: anything before them is a street or a neighbourhood.
        kept = [p for p in parts if not _is_street(p)][-2:] + country
    # A street with no commas still says which country it is in.
    return ", ".join(kept) or city_and_country(location)


def _is_country(part: str) -> bool:
    code = country_code(part)
    return bool(code) and not is_hub_city(part)
