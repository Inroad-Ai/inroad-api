"""Fills a founder's product from what their own website says. Only empty parts
are filled, so nothing the founder typed is replaced. The web app fills its
form by the same rules (lib/founder/site-read.ts); keep the two in step."""

from __future__ import annotations

import re
from collections.abc import Iterable
from urllib.parse import urlsplit

from pydantic import ValidationError

from app.journeys.founder.schemas import FounderIntent
from app.pipelines.founder_customers.schemas.founder import (
    CustomerKind,
    CustomerType,
    FounderProduct,
    Where,
)
from app.pipelines.founder_customers.schemas.product_read import ProductSuggestion, Sourced

NAME_MAX = 60
NAME_MAX_WORDS = 8
ONE_LINER_MAX = 300
SHORT_MAX = 200
LONG_MAX = 4000
MAX_FEATURES = 30
MAX_SIGNALS = 10
MAX_TITLES = 10
MAX_LEFT_OUT = 100
TYPE_ID_MAX = 36

_PLACE_WORDS = frozenset(
    {
        "clinic",
        "restaurant",
        "salon",
        "shop",
        "store",
        "school",
        "gym",
        "hotel",
        "pharmacy",
        "dentist",
        "dental",
        "cafe",
        "bakery",
        "bar",
        "pub",
        "spa",
        "barber",
        "hospital",
        "nursery",
        "daycare",
        "kindergarten",
        "hostel",
        "motel",
        "florist",
        "optician",
        "chiropractor",
        "physiotherapist",
        "vet",
        "veterinary",
        "garage",
        "medical",
        "health",
        "surgery",
        "doctor",
        "diner",
        "laundromat",
    }
)
_COMMUNITY_WORDS = frozenset(
    {
        "meetup",
        "group",
        "community",
        "forum",
        "club",
        "subreddit",
        "society",
    }
)
_ONLINE_WORDS = frozenset({"online", "ecommerce", "virtual", "digital"})
# What follows these words only narrows the name ("Dental clinics in Leeds").
_QUALIFIER = re.compile(r"\s(?:in|near|around|across|for|with|that|who|of)\s.*$")
# "Owners of clinics" and "Clinic owners" are found where the clinics are.
_RUNS_IT = frozenset({"owner", "manager", "operator", "practice", "centre", "center", "business"})
_RUNS_IT_OF = re.compile(r"^\s*(?:owners?|managers?|operators?)\s+of\s+")
# After a plural place word, these make it a company that serves places.
_COMPANY_WORDS = frozenset(
    {
        "software",
        "company",
        "agency",
        "reseller",
        "supplier",
        "platform",
        "startup",
        "firm",
        "vendor",
        "distributor",
        "consultant",
        "manufacturer",
        "maker",
        "app",
        "tool",
        "system",
        "brand",
        "group",
        "network",
    }
)
# "Private clinics Lahore": the city can be up to this many words.
_CITY_WORDS = 2


def _is_word(word: str, base: str) -> bool:
    return word in (base, f"{base}s", f"{base}es") or (
        base.endswith("y") and word == f"{base[:-1]}ies"
    )


def _is_one_of(word: str, bases: Iterable[str]) -> bool:
    return any(_is_word(word, base) for base in bases)


def _names_a_place(words: list[str]) -> bool:
    if len(words) > 1 and _is_one_of(words[-1], _RUNS_IT):
        words = words[:-1]
    if _is_one_of(words[-1], _PLACE_WORDS):
        return True
    after = words[-_CITY_WORDS:]
    plural = [w not in _PLACE_WORDS and _is_one_of(w, _PLACE_WORDS) for w in words]
    return any(plural[-_CITY_WORDS - 1 : -1]) and not any(
        _is_one_of(word, _COMPANY_WORDS) for word in after
    )


def guess_kind(name: str) -> CustomerKind:
    """The last word before any "in ..." or "for ..." decides: "Dental clinics"
    are places, "Dental software resellers" are companies. inroad-web guesses
    the same way (lib/founder/product.ts); change both together."""
    plain = _QUALIFIER.sub("", _RUNS_IT_OF.sub("", name.lower()))
    words = [w for w in re.split(r"[^\w]+|[\d_]+", plain) if w]
    if not words or _ONLINE_WORDS & set(words):
        return "company"
    if _is_one_of(words[-1], _COMMUNITY_WORDS):
        return "community"
    return "place" if _names_a_place(words) else "company"


def _clip(text: str, most: int) -> str:
    return text.strip()[:most].strip()


def _value(found: Sourced | None) -> str:
    return found.value.strip() if found else ""


def _short(found: Iterable[Sourced], most: int) -> list[str]:
    values = (_clip(item.value, SHORT_MAX) for item in found)
    return list(dict.fromkeys(value for value in values if value))[:most]


def _name(found: Sourced | None) -> str:
    """A read can hand back a headline as the name; that is not a name."""
    name = _value(found)
    if len(name) > NAME_MAX or len(name.split()) > NAME_MAX_WORDS:
        return ""
    return "" if re.search(r"[.!?]\s|\n", name) else name


def _first_sentence(text: str) -> str:
    return re.split(r"(?<=[.!?])\s", text.strip(), maxsplit=1)[0]


def _type_id(name: str, taken: set[str]) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:TYPE_ID_MAX].rstrip("-")
    base = slug or "customers"
    unique, count = base, 2
    while unique in taken:
        unique, count = f"{base}-{count}", count + 1
    taken.add(unique)
    return unique


def _signals(text: str) -> list[str]:
    lines = (_clip(line, SHORT_MAX) for line in text.split("\n"))
    return [line for line in lines if line][:MAX_SIGNALS]


def _customer_types(
    found: ProductSuggestion, one_liner: str, category: str, titles: list[str]
) -> list[CustomerType]:
    """The main kind of buyer on the site. The others are only offered in the
    web app: each one is a search of its own that nobody asked for."""
    named = [(s.name.strip(), s.why.strip()) for s in found.segments if s.name.strip()]
    if not named:
        who = f"Teams with a {titles[0]}" if titles else f"Buyers of {category}"
        named = [(who, one_liner)]
    taken: set[str] = set()
    return [
        CustomerType(
            id=_type_id(name, taken),
            kind=guess_kind(name),
            name=_clip(name, SHORT_MAX),
            description=_clip(why or one_liner, LONG_MAX),
            signals=_signals(why) or _signals(one_liner),
            buyer_titles=titles,
        )
        for name, why in named[:1]
    ]


def _product(
    saved: FounderProduct | None, found: ProductSuggestion, website: str
) -> FounderProduct:
    """A saved product is complete, so only its optional parts can be empty."""
    features = _short(found.features, MAX_FEATURES)
    works_with = _short(found.works_with, MAX_FEATURES)
    price = _clip(_value(found.price), SHORT_MAX) or None
    if saved is not None:
        return FounderProduct.model_validate(
            saved.model_dump()
            | {
                "website": saved.website or website,
                "features": saved.features or features,
                "works_with": saved.works_with or works_with,
                "price": saved.price or price,
            }
        )
    host = (urlsplit(website).hostname or website).removeprefix("www.")
    name = _name(found.name) or host
    description = _value(found.description)
    # A site rarely states every field; what is missing comes from what it did say.
    one_liner = _clip(
        _value(found.one_liner)
        or _first_sentence(description)
        or _value(found.strongest_claim)
        or _value(found.category)
        or name,
        ONE_LINER_MAX,
    )
    return FounderProduct.model_validate(
        {
            "name": name,
            "website": website,
            "one_liner": one_liner,
            "description": _clip(description or one_liner, LONG_MAX),
            "category": _clip(_value(found.category) or one_liner, SHORT_MAX),
            "features": features,
            "works_with": works_with,
            "price": price,
            "kind": found.kind or "software",
        }
    )


def fill(saved: FounderIntent, found: ProductSuggestion, website: str) -> FounderIntent | None:
    """The product ready to be searched for, or None when the founder still has
    to say something: a place is found on a map, so it needs a city."""
    try:
        product = _product(saved.product, found, website)
        titles = _short(found.who_pays, MAX_TITLES)
        types = saved.customer_types or _customer_types(
            found, product.one_liner, product.category, titles
        )
        # Customers the site names already buy, so the search leaves them out.
        left_out = [*saved.exclude.companies, *_short(found.customers_named, MAX_LEFT_OUT)]
        filled = FounderIntent.model_validate(
            saved.model_dump()
            | {
                "product": product.model_dump(),
                "customer_types": [each.model_dump() for each in types],
                "where": (saved.where or Where(scope="worldwide")).model_dump(),
                "exclude": {
                    "companies": list(dict.fromkeys(left_out))[:MAX_LEFT_OUT],
                    "kinds": saved.exclude.kinds,
                },
            }
        )
    except ValidationError:
        return None
    where = filled.where
    if any(t.kind == "place" for t in filled.customer_types) and not (where and where.cities):
        return None
    return filled
