"""Code checks on the people of a round, after sourcing's own: repeats merged
across sources and rounds, then anyone the user already has, turned down or
never wants to contact, and at most a few per organization."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Awaitable, Callable
from typing import NamedTuple

from app.pipelines.meet_people.schemas.meet import Candidate
from app.pipelines.meet_people.services.ranking import left_out

MAX_PER_ORG = 3

_LEGAL_SUFFIX = re.compile(r"\b(inc|llc|ltd|limited|gmbh|corp|co|pvt|private)\b")


class Known(NamedTuple):
    """Someone already in this goal. `status` is "dismissed" (turned down),
    "contacted" (the user acts on them) or "saved" (found by an earlier search)."""

    name: str
    status: str
    org: str | None = None
    domain: str | None = None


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


def _org_words(org: str | None) -> str:
    words = " ".join(re.findall(r"[^\W_]+", (org or "").lower()))
    return " ".join(_LEGAL_SUFFIX.sub(" ", words).split())


def differs(known: Known, person: Candidate) -> bool:
    """Two people with one name: true only when an organization or domain is
    known for both and none of them agrees."""
    pairs = [
        (_org_words(known.org), _org_words(person.org)),
        ((known.domain or "").lower(), (person.org_domain or "").lower()),
    ]
    compared = [(a, b) for a, b in pairs if a and b]
    return bool(compared) and all(a != b for a, b in compared)


def other_org(a: str | None, b: str | None) -> bool:
    """Both organizations are known and they are not the same one."""
    one, two = _org_words(a), _org_words(b)
    return bool(one and two) and one != two


def status_of(known: list[Known], person: Candidate) -> str | None:
    """The strictest thing already known about this person, or None."""
    name = norm_name(person.name)
    found = {k.status for k in known if norm_name(k.name) == name and not differs(k, person)}
    return next((s for s in ("dismissed", "contacted", "saved") if s in found), None)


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
    for field in (
        "title", "org", "org_domain", "place", "context", "email", "email_status", "open_to_talk"
    ):  # fmt: skip
        if getattr(into, field) is None:
            setattr(into, field, getattr(other, field))
    for field in ("website", "linkedin", "github", "contact"):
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
    known: list[Known],
    is_blocked: Callable[[str | None, str | None], Awaitable[bool]],
    removed: Counter[str],
    max_per_org: int = MAX_PER_ORG,
    leave_out_titles: list[str] | None = None,
    over_limit: list[Candidate] | None = None,
) -> list[Candidate]:
    """`known` is who is already in this goal. A "saved" one is kept, and
    stored once per goal by the save.
    `is_blocked(email, domain)` asks do_not_contact. `over_limit` collects
    those who passed everything but their organization's limit."""
    per_org: Counter[str] = Counter()
    kept: list[Candidate] = []
    for person in people:
        status = status_of(known, person)
        if status == "dismissed":
            removed["dismissed"] += 1
            continue
        if status == "contacted":
            removed["already_saved"] += 1
            continue
        if status is None and left_out(person.title, leave_out_titles or []):
            removed["left_out_title"] += 1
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
            if over_limit is not None:
                over_limit.append(person)
            continue
        per_org[org] += 1
        kept.append(person)
    return kept
