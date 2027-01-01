"""Which of the people a company lists on its own site is the one to write to,
from the buyer titles the founder gave. Rules only. Pure."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

from app.pipelines.founder_customers.services.employers import works_elsewhere
from app.schemas.sourcing import SourcingPerson

# How well a title fits, best first.
BUYER, SAME_TEAM, LEADER = 3, 2, 1

_WORD = re.compile(r"[a-z0-9]+")
_FILLER = frozenset({"of", "the", "and", "for", "a", "an", "at", "in", "or", "co"})
_FULL = {
    "cto": "chief technology officer",
    "ceo": "chief executive officer",
    "coo": "chief operating officer",
    "cmo": "chief marketing officer",
    "cio": "chief information officer",
    "ciso": "chief information security officer",
    "cpo": "chief product officer",
    "sre": "site reliability engineering",
    "cofounder": "founder",
    "engineer": "engineering",
    "engineers": "engineering",
    "operations": "operating",
}
# These say how senior someone is, not what they look after.
_RANK = frozenset(
    {
        "executive", "chief", "officer", "vp", "president", "head", "director", "manager",
        "lead", "senior", "general", "managing", "founder",
    }
)  # fmt: skip
# One team under many names: whoever runs it buys for it.
_TECH = frozenset(
    {
        "engineering", "technology", "technical", "platform", "infrastructure", "devops",
        "reliability", "software", "cloud", "developer", "it",
    }
)  # fmt: skip
_SENIOR = frozenset({"founder", "c_level", "vp", "head_or_director", "manager"})
_TOPS = (
    {"founder"},
    {"owner"},
    {"proprietor"},
    {"president"},
    {"managing", "director"},
    {"chief", "executive", "officer"},
)
# "CEO if under 30 people": the condition is not part of the title.
_CONDITION = re.compile(r"\s*(\(|\b(if|when|where|for companies)\b).*", re.IGNORECASE)


def _words(title: str) -> set[str]:
    text = title.casefold().replace("vice president", "vp")
    full = " ".join(_FULL.get(word, word) for word in _WORD.findall(text))
    return set(full.split()) - _FILLER


def _topics(words: set[str]) -> set[str]:
    return {"tech" if word in _TECH else word for word in words - _RANK}


def _job(title: str) -> set[str]:
    """The words about the job. After a comma is often the employer ("Chief
    Communications Officer, Honor Technology"), so that part counts only when
    the first one names no team ("VP, Engineering")."""
    first = _words(title.split(",", 1)[0])
    return first if _topics(first) or any(top <= first for top in _TOPS) else _words(title)


def fit_of(title: str, seniority: str | None, buyer_titles: Sequence[str]) -> tuple[int, int]:
    """(fit, position of the buyer title that fits). Fit 0 is nobody to
    write to: an engineer is not who buys an engineering tool."""
    words = _job(title)
    wanted_words = [_words(_CONDITION.sub("", wanted)) for wanted in buyer_titles]
    for position, need in enumerate(wanted_words):
        if need and need <= words:
            return BUYER, position
    if seniority in _SENIOR:
        for position, need in enumerate(wanted_words):
            if _topics(need) & _topics(words):
                return SAME_TEAM, position
    # In a small company the boss decides.
    return (LEADER, 0) if any(top <= words for top in _TOPS) else (0, 0)


@dataclass(frozen=True)
class Buyer:
    name: str
    title: str
    source_url: str
    email: str | None = None
    profile: str | None = None
    # Every public page of theirs the company links to.
    pages: tuple[str, ...] = ()


def _channels(person: SourcingPerson) -> tuple[str | None, str | None]:
    channels = {channel.kind: channel.value for channel in reversed(person.channels)}
    return channels.get("email"), channels.get("profile_link")


def _pages(person: SourcingPerson) -> tuple[str, ...]:
    return tuple(channel.value for channel in person.channels if channel.kind == "profile_link")


def buyer_by_id(
    people: Sequence[SourcingPerson], person_id: UUID, own_names: Sequence[str]
) -> Buyer | None:
    """The person sourcing chose, as a buyer: their first staff role that a page
    shows. None when they are gone or no page shows a role, and the rules then
    choose."""
    for person in people:
        if person.id != person_id:
            continue
        email, profile = _channels(person)
        for affiliation in person.affiliations:
            if affiliation.kind != "staff":
                continue
            for role in affiliation.roles:
                evidence = [*role.evidence, *affiliation.evidence]
                if evidence and not works_elsewhere(role.title, own_names):
                    return Buyer(
                        person.display_name,
                        role.title,
                        evidence[0].page_url,
                        email,
                        profile,
                        _pages(person),
                    )
    return None


def ranked_buyers(
    people: Sequence[SourcingPerson], buyer_titles: Sequence[str], own_names: Sequence[str]
) -> list[Buyer]:
    """Everyone on the staff who could decide, best fit first. Board members,
    advisors and people whose title names another employer do not buy. Among
    equals, someone with an address or profile, then page order."""
    ranked: list[tuple[tuple[int, int, int], Buyer]] = []
    for person in people:
        email, profile = _channels(person)
        best: tuple[tuple[int, int, int], Buyer] | None = None
        for affiliation in person.affiliations:
            if affiliation.kind != "staff":
                continue
            for role in affiliation.roles:
                fit, position = fit_of(role.title, role.seniority, buyer_titles)
                evidence = [*role.evidence, *affiliation.evidence]
                if not fit or not evidence or works_elsewhere(role.title, own_names):
                    continue
                score = (fit, -position, (2 if email else 0) + (1 if profile else 0))
                if best is None or score > best[0]:
                    page = evidence[0].page_url
                    best = (
                        score,
                        Buyer(
                            person.display_name, role.title, page, email, profile, _pages(person)
                        ),
                    )
        if best is not None:
            ranked.append(best)
    ranked.sort(key=lambda each: each[0], reverse=True)
    return [buyer for _, buyer in ranked]


def best_buyer(
    people: Sequence[SourcingPerson], buyer_titles: Sequence[str], own_names: Sequence[str]
) -> Buyer | None:
    """The best fit on the staff, or None."""
    return next(iter(ranked_buyers(people, buyer_titles, own_names)), None)
