"""Code checks on the people of a round, after sourcing's own: repeats merged
across sources and rounds, then anyone the user already has, turned down or
never wants to contact, and at most a few per organization."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Awaitable, Callable

from app.pipelines.meet_people.schemas.meet import Candidate

MAX_PER_ORG = 3


def norm_name(name: str) -> str:
    return " ".join(name.lower().split())


def names_person(name: str, quote: str) -> bool:
    """The quote holds the full name as whole words, whatever its case: "Sam"
    is not in "Samsung", and one word alone is not a name."""
    words = name.split()
    if len(words) < 2:
        return False
    pattern = r"(?<!\w)" + r"\s+".join(re.escape(w) for w in words) + r"(?!\w)"
    return re.search(pattern, quote, re.IGNORECASE) is not None


def _org(person: Candidate) -> str:
    return (person.org_domain or person.org or "").lower().strip()


def same_person(a: Candidate, b: Candidate) -> bool:
    """Same name, and the same org domain or the same profile link."""
    if norm_name(a.name) != norm_name(b.name):
        return False
    if a.org_domain and a.org_domain == b.org_domain:
        return True
    links = [(a.links.linkedin, b.links.linkedin), (a.links.github, b.links.github)]
    if any(x and x == y for x, y in links):
        return True
    return bool(_org(a)) and _org(a) == _org(b)


def merge_into(into: Candidate, other: Candidate) -> None:
    urls = {s.url for s in into.sources}
    into.sources += [s for s in other.sources if s.url not in urls]
    into.found_by = list(dict.fromkeys(into.found_by + other.found_by))
    for field in ("title", "org", "org_domain", "place", "context", "email", "email_status"):
        if getattr(into, field) is None:
            setattr(into, field, getattr(other, field))
    for field in ("website", "linkedin", "github"):
        if getattr(into.links, field) is None:
            setattr(into.links, field, getattr(other.links, field))


def dedupe(people: list[Candidate], removed: Counter[str]) -> list[Candidate]:
    kept: list[Candidate] = []
    for person in people:
        match = next((k for k in kept if same_person(k, person)), None)
        if match is None:
            kept.append(person)
        else:
            merge_into(match, person)
            removed["duplicate"] += 1
    return kept


async def gate(
    people: list[Candidate],
    *,
    known: dict[str, str],
    is_blocked: Callable[[str | None, str | None], Awaitable[bool]],
    removed: Counter[str],
    max_per_org: int = MAX_PER_ORG,
) -> list[Candidate]:
    """`known` maps a normalized name already in this goal to "dismissed"
    (turned down), "contacted" (the user acts on them) or "saved" (found by
    an earlier search: kept, and stored once per goal by the save).
    `is_blocked(email, domain)` asks do_not_contact."""
    per_org: Counter[str] = Counter()
    kept: list[Candidate] = []
    for person in people:
        status = known.get(norm_name(person.name))
        if status == "dismissed":
            removed["dismissed"] += 1
            continue
        if status == "contacted":
            removed["already_saved"] += 1
            continue
        email_domain = person.email.rpartition("@")[2].lower() if person.email else None
        domains = {d for d in (person.org_domain, email_domain) if d}
        if person.email and await is_blocked(person.email.lower(), email_domain):
            removed["do_not_contact"] += 1
            continue
        if any([await is_blocked(None, d) for d in domains]):
            removed["do_not_contact"] += 1
            continue
        org = _org(person)
        if org and per_org[org] >= max_per_org:
            removed["too_many_from_org"] += 1
            continue
        per_org[org] += 1
        kept.append(person)
    return kept
