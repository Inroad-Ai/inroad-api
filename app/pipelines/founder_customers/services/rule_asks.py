"""The founder's checks as statements the search's model can answer from a
company's own pages. The exact-word check (services/fit.py) stays first; an
answer only fills in what it could not tell. Pure: no database here."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence

from app.pipelines.founder_customers.schemas.fit import FounderCheck
from app.pipelines.founder_customers.schemas.founder import Customer, CustomerType, RuleAnswer
from app.pipelines.founder_customers.schemas.search_controls import EMAIL_IN_TEXT
from app.pipelines.founder_customers.schemas.sourcing import SourcingRule

RECENT_DAYS = 180
MAX_WORDS = 30


def _said(words: Sequence[str]) -> list[str]:
    # Sourcing refuses a brief with an email address in it.
    kept = (word.strip()[:200] for word in words if not EMAIL_IN_TEXT.search(word))
    return list(dict.fromkeys(word for word in kept if word))[:MAX_WORDS]


def rule_for(
    check: FounderCheck, *, types: Sequence[CustomerType], works_with: Sequence[str]
) -> SourcingRule | None:
    """None for a check no page can answer: a named person and a way in are
    worked out from what we found."""
    within_days = None
    words = _said(check.words)
    any_of = ", ".join(words)
    if check.kind == "signals":
        words = _said([signal for kind in types for signal in kind.signals])
        text = "It shows one of the signs listed for its own CUSTOMER TYPE."
    elif check.kind == "tools":
        words = _said(works_with)
        text = f"It uses or works with at least one of these: {', '.join(words)}"
    elif check.kind == "recent":
        text, within_days = "It did, launched or said something of its own.", RECENT_DAYS
    elif check.kind == "mentions":
        label = "" if EMAIL_IN_TEXT.search(check.label) else f"{check.label}. "
        text = f"{label}This is about: {any_of}"
    elif check.kind == "avoid":
        text = f"It is, has or does at least one of these: {any_of}"
    else:
        return None
    if not words and check.kind != "recent":
        return None
    text = text[:400]
    # Named after what is asked: a changed check never takes an old answer.
    asked = json.dumps([text, words, within_days])
    name = hashlib.sha1(asked.encode()).hexdigest()[:16]
    return SourcingRule(id=name, text=text, words=words, within_days=within_days)


def rules_for(
    checks: Sequence[FounderCheck], *, types: Sequence[CustomerType], works_with: Sequence[str]
) -> list[SourcingRule]:
    rules = (rule_for(check, types=types, works_with=works_with) for check in checks)
    return list({rule.id: rule for rule in rules if rule is not None}.values())


def answer_to(
    check: FounderCheck,
    customer: Customer,
    *,
    types: Sequence[CustomerType],
    works_with: Sequence[str],
) -> RuleAnswer | None:
    if not customer.rules:
        return None
    rule = rule_for(check, types=types, works_with=works_with)
    return next((a for a in customer.rules if rule is not None and a.id == rule.id), None)
