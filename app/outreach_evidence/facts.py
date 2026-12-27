from __future__ import annotations

from app.models.company import Company
from app.models.person import Person
from app.outreach_evidence.company_facts import company_facts
from app.outreach_evidence.schemas import Fact, FactKind, Strength
from app.outreach_evidence.strength import source_strength
from app.pipelines.meet_people.models.meet_people import PersonSource

_MAX_FIT_FACTS = 3
# What a check writes when it found nothing (meet people scoring). Never a fact.
_NOTHING_FOUND = {"not stated"}


def _source_fact(index: int, source: PersonSource) -> Fact:
    strength = source_strength(source.kind)
    kind = FactKind.work if strength is Strength.specific else FactKind.page
    return Fact(
        id=f"source-{index}",
        text=source.quote,
        kind=kind,
        source_url=source.url,
        seen_at=source.seen_at,
        strength=strength,
    )


def _fit_evidence(person: Person) -> list[str]:
    checks = [c for c in (person.fit_breakdown or []) if isinstance(c, dict)]
    found = [str(c["evidence"]).strip() for c in checks if c.get("evidence")]
    real = [t for t in found if t and t.casefold().rstrip(".") not in _NOTHING_FOUND]
    return real[:_MAX_FIT_FACTS]


def build_facts(
    person: Person, sources: list[PersonSource], company: Company | None = None
) -> list[Fact]:
    """Every sourced statement about the person, strongest first. Of two facts
    with the same text, the stronger is kept."""
    facts = [_source_fact(i, s) for i, s in enumerate(sources)]
    for i, text in enumerate(_fit_evidence(person)):
        facts.append(
            Fact(
                id=f"fit-{i}",
                text=text,
                kind=FactKind.page,
                source_url=person.source_url,
                strength=Strength.generic,
            )
        )
    if company is not None:
        facts.extend(company_facts(company))
    bio = person.headline or person.title
    if bio:
        facts.append(Fact(id="headline", text=bio, kind=FactKind.bio, strength=Strength.generic))
    if person.why:
        facts.append(
            Fact(
                id="why",
                text=person.why,
                kind=FactKind.reason,
                strength=Strength.generic,
                quotable=False,
            )
        )
    unique: dict[str, Fact] = {}
    for fact in facts:
        key = fact.text.casefold()
        if key not in unique or fact.strength > unique[key].strength:
            unique[key] = fact
    return sorted(unique.values(), key=lambda f: f.strength, reverse=True)
